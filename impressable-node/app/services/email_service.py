"""
Email Digest Delivery Service

Sends email notifications for wantlist deal matches with support for:
- Instant alerts (single deal found)
- Hourly digests (multiple deals aggregated)
- Daily digests (summary of all day's matches)

Supports multiple email backends:
- SMTP (Gmail, SendGrid, Mailgun, etc.)
- SendGrid API (recommended for production)
- Amazon SES (for AWS deployment)

Environment Variables:
- EMAIL_BACKEND: smtp, sendgrid, ses, or console (default: console for testing)
- SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD (for SMTP)
- SMTP_TIMEOUT_SECONDS: how long to wait for the SMTP server (default 20)
- SENDGRID_API_KEY (for SendGrid)
- AWS_SES_REGION (for Amazon SES)
- EMAIL_FROM_ADDRESS: Sender email address
- EMAIL_FROM_NAME: Sender display name (default: "GradeCast")
"""

import logging
import os
import smtplib
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from enum import Enum
from typing import Dict, List, Optional

# Configure logging
logger = logging.getLogger(__name__)


# =============================================================================
# Configuration
# =============================================================================


class EmailBackend(str, Enum):
    """Supported email backends."""

    console = "console"  # Log to console (testing)
    smtp = "smtp"  # Generic SMTP
    sendgrid = "sendgrid"  # SendGrid API
    ses = "ses"  # Amazon SES


def get_email_config() -> Dict:
    """Load email configuration from environment variables."""
    return {
        "backend": os.getenv("EMAIL_BACKEND", "console"),
        # No default: the address is the owner's to choose (alpha M2.12, plan decision 11). It must be on a
        # domain the mail service may send for. The old default was an address of an old name.
        "from_address": (os.getenv("EMAIL_FROM_ADDRESS", "") or "").strip(),
        "from_name": os.getenv("EMAIL_FROM_NAME", "GradeCast"),
        # SMTP config
        "smtp_host": os.getenv("SMTP_HOST", "smtp.gmail.com"),
        "smtp_port": int(os.getenv("SMTP_PORT", "587")),
        "smtp_username": os.getenv("SMTP_USERNAME", ""),
        "smtp_password": os.getenv("SMTP_PASSWORD", ""),
        "smtp_use_tls": os.getenv("SMTP_USE_TLS", "true").lower() == "true",
        # Without a limit a mail server that stops answering holds the sender for ever.
        "smtp_timeout": float(os.getenv("SMTP_TIMEOUT_SECONDS", "") or 20),
        # SendGrid config
        "sendgrid_api_key": os.getenv("SENDGRID_API_KEY", ""),
        # AWS SES config
        "ses_region": os.getenv("AWS_SES_REGION", "us-east-1"),
    }


# =============================================================================
# Email Templates
# =============================================================================


def render_instant_alert_html(deal_match: Dict, rule: Dict) -> str:
    """Render HTML email for instant deal alert."""
    savings_percent = deal_match.get("savings_percent", 0)
    total_cost = deal_match.get("total_cost", 0)
    user_max_price = deal_match.get("user_max_price", 0)

    return f"""
<!DOCTYPE html>
<html>
<head>
    <style>
        body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
        .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
        .header {{ background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); 
                   color: white; padding: 20px; border-radius: 8px 8px 0 0; }}
        .content {{ background: white; padding: 20px; border: 1px solid #e2e8f0; }}
        .deal-card {{ background: #f7fafc; border-left: 4px solid #48bb78; padding: 15px; margin: 15px 0; }}
        .price {{ font-size: 24px; font-weight: bold; color: #48bb78; }}
        .savings {{ color: #e53e3e; font-weight: bold; }}
        .button {{ display: inline-block; background: #667eea; color: white; 
                   padding: 12px 24px; text-decoration: none; border-radius: 6px; 
                   margin: 15px 0; }}
        .footer {{ background: #f7fafc; padding: 15px; text-align: center; 
                   font-size: 12px; color: #718096; border-radius: 0 0 8px 8px; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1 style="margin: 0;">🎯 Deal Alert!</h1>
            <p style="margin: 5px 0 0 0;">We found a match for your wantlist</p>
        </div>
        
        <div class="content">
            <h2 style="margin-top: 0;">{deal_match.get('listing_title', 'Comic Book')}</h2>
            
            <div class="deal-card">
                <p style="margin: 0 0 10px 0; font-size: 14px; color: #718096;">
                    {rule.get('series_name', '')} #{rule.get('issue_number', '')}
                </p>
                
                <div class="price">${total_cost:.2f}</div>
                <p style="margin: 5px 0;">
                    Your max price: ${user_max_price:.2f} 
                    <span class="savings">Save {savings_percent:.0f}%!</span>
                </p>
                
                <p style="margin: 10px 0 0 0; font-size: 14px;">
                    <strong>Seller:</strong> {deal_match.get('seller_name', 'Unknown')}
                    {f" ({deal_match.get('seller_feedback', 0)} feedback)" if deal_match.get('seller_feedback') else ''}
                </p>
                
                {f'<p style="margin: 5px 0 0 0; font-size: 14px;"><strong>Condition:</strong> {deal_match.get("condition_description")}</p>' 
                 if deal_match.get('condition_description') else ''}
            </div>
            
            <a href="{deal_match.get('listing_url', '#')}" class="button">
                View Listing on {deal_match.get('provider', 'Marketplace').title()}
            </a>
            
            <p style="font-size: 12px; color: #718096; margin-top: 20px;">
                ⚠️ Act fast! Great deals don't last long. This listing matches your saved wantlist criteria.
            </p>
        </div>
        
        <div class="footer">
            <p>You're receiving this because you set up a wantlist alert for this comic.</p>
            <p>
                <a href="https://app.impressable.com/wantlist" style="color: #667eea;">
                    Manage your wantlist
                </a>
            </p>
        </div>
    </div>
</body>
</html>
"""


def render_hourly_digest_html(deal_matches: List[Dict], rules_map: Dict) -> str:
    """Render HTML email for hourly digest of multiple deals."""
    deals_count = len(deal_matches)
    total_savings = sum(deal.get("savings", 0) for deal in deal_matches)

    deals_html = ""
    for deal in deal_matches:
        rule = rules_map.get(deal.get("wantlist_rule_id"), {})
        deals_html += f"""
        <div class="deal-card">
            <h3 style="margin: 0 0 10px 0;">{deal.get('listing_title', 'Comic Book')}</h3>
            <p style="margin: 0; color: #718096; font-size: 14px;">
                {rule.get('series_name', '')} #{rule.get('issue_number', '')}
            </p>
            <div class="price">${deal.get('total_cost', 0):.2f}</div>
            <p style="margin: 5px 0;">
                Save {deal.get('savings_percent', 0):.0f}% (${deal.get('savings', 0):.2f})
            </p>
            <a href="{deal.get('listing_url', '#')}" class="button">View Listing</a>
        </div>
        """

    return f"""
<!DOCTYPE html>
<html>
<head>
    <style>
        body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
        .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
        .header {{ background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); 
                   color: white; padding: 20px; border-radius: 8px 8px 0 0; }}
        .content {{ background: white; padding: 20px; border: 1px solid #e2e8f0; }}
        .deal-card {{ background: #f7fafc; border-left: 4px solid #48bb78; padding: 15px; margin: 15px 0; }}
        .price {{ font-size: 20px; font-weight: bold; color: #48bb78; }}
        .button {{ display: inline-block; background: #667eea; color: white; 
                   padding: 10px 20px; text-decoration: none; border-radius: 6px; 
                   margin: 10px 0; font-size: 14px; }}
        .footer {{ background: #f7fafc; padding: 15px; text-align: center; 
                   font-size: 12px; color: #718096; border-radius: 0 0 8px 8px; }}
        .stats {{ background: #f7fafc; padding: 15px; border-radius: 6px; margin: 15px 0; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1 style="margin: 0;">📬 Hourly Deal Digest</h1>
            <p style="margin: 5px 0 0 0;">Your wantlist matches in the last hour</p>
        </div>
        
        <div class="content">
            <div class="stats">
                <strong>{deals_count}</strong> new deal{'' if deals_count == 1 else 's'} found • 
                <strong>${total_savings:.2f}</strong> total potential savings
            </div>
            
            {deals_html}
            
            <a href="https://app.impressable.com/wantlist/deals" class="button" 
               style="display: block; text-align: center; margin: 20px 0;">
                View All Deals in App
            </a>
        </div>
        
        <div class="footer">
            <p>You're receiving hourly digests for your active wantlist rules.</p>
            <p>
                <a href="https://app.impressable.com/wantlist/settings" style="color: #667eea;">
                    Change notification preferences
                </a>
            </p>
        </div>
    </div>
</body>
</html>
"""


def render_daily_digest_html(
    deal_matches: List[Dict], rules_map: Dict, stats: Dict
) -> str:
    """Render HTML email for daily digest summary."""
    deals_count = len(deal_matches)
    total_savings = sum(deal.get("savings", 0) for deal in deal_matches)
    active_rules = stats.get("active_rules", 0)

    # Show top 5 deals by savings percentage
    top_deals = sorted(
        deal_matches, key=lambda d: d.get("savings_percent", 0), reverse=True
    )[:5]

    deals_html = ""
    for deal in top_deals:
        rule = rules_map.get(deal.get("wantlist_rule_id"), {})
        deals_html += f"""
        <div class="deal-card">
            <h3 style="margin: 0 0 10px 0;">{deal.get('listing_title', 'Comic Book')}</h3>
            <p style="margin: 0; color: #718096; font-size: 14px;">
                {rule.get('series_name', '')} #{rule.get('issue_number', '')}
            </p>
            <div class="price">${deal.get('total_cost', 0):.2f}</div>
            <p style="margin: 5px 0;">
                Save {deal.get('savings_percent', 0):.0f}% (${deal.get('savings', 0):.2f})
            </p>
            <a href="{deal.get('listing_url', '#')}" class="button">View Listing</a>
        </div>
        """

    return f"""
<!DOCTYPE html>
<html>
<head>
    <style>
        body {{ font-family: Arial, sans-serif; line-height: 1.6; color: #333; }}
        .container {{ max-width: 600px; margin: 0 auto; padding: 20px; }}
        .header {{ background: linear-gradient(135deg, #667eea 0%, #764ba2 100%); 
                   color: white; padding: 20px; border-radius: 8px 8px 0 0; }}
        .content {{ background: white; padding: 20px; border: 1px solid #e2e8f0; }}
        .deal-card {{ background: #f7fafc; border-left: 4px solid #48bb78; padding: 15px; margin: 15px 0; }}
        .price {{ font-size: 20px; font-weight: bold; color: #48bb78; }}
        .button {{ display: inline-block; background: #667eea; color: white; 
                   padding: 10px 20px; text-decoration: none; border-radius: 6px; 
                   margin: 10px 0; font-size: 14px; }}
        .footer {{ background: #f7fafc; padding: 15px; text-align: center; 
                   font-size: 12px; color: #718096; border-radius: 0 0 8px 8px; }}
        .stats {{ background: #edf2f7; padding: 20px; border-radius: 6px; margin: 15px 0; }}
        .stat-item {{ display: inline-block; margin: 0 15px; }}
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1 style="margin: 0;">📊 Daily Deal Summary</h1>
            <p style="margin: 5px 0 0 0;">{datetime.now().strftime('%B %d, %Y')}</p>
        </div>
        
        <div class="content">
            <div class="stats">
                <div class="stat-item">
                    <div style="font-size: 28px; font-weight: bold; color: #667eea;">{deals_count}</div>
                    <div style="font-size: 14px; color: #718096;">New Deals</div>
                </div>
                <div class="stat-item">
                    <div style="font-size: 28px; font-weight: bold; color: #48bb78;">${total_savings:.0f}</div>
                    <div style="font-size: 14px; color: #718096;">Total Savings</div>
                </div>
                <div class="stat-item">
                    <div style="font-size: 28px; font-weight: bold; color: #ed8936;">{active_rules}</div>
                    <div style="font-size: 14px; color: #718096;">Active Watchlists</div>
                </div>
            </div>
            
            <h2>Top Deals Today</h2>
            {deals_html if deals_html else '<p style="color: #718096;">No deals found today. We will keep watching!</p>'}
            
            <a href="https://app.impressable.com/wantlist/deals" class="button" 
               style="display: block; text-align: center; margin: 20px 0;">
                View All Deals in App
            </a>
        </div>
        
        <div class="footer">
            <p>Your daily wantlist summary • 
               <a href="https://app.impressable.com/wantlist/settings" style="color: #667eea;">
                   Change preferences
               </a>
            </p>
        </div>
    </div>
</body>
</html>
"""


# =============================================================================
# Email Sending Functions
# =============================================================================


REAL_BACKENDS = ("smtp", "sendgrid", "ses")


def sender_problem() -> Optional[str]:
    """Why a real mail service cannot send as this process is set up, or None.

    Writing emails to the log (``console``) needs no sender address. A real service does, and with none
    set there is none: nothing is sent rather than an email from an address nobody chose.
    """
    config = get_email_config()
    if config["backend"] in REAL_BACKENDS and not config["from_address"]:
        return "EMAIL_FROM_ADDRESS is not set, so an email would have no sender"
    return None


async def send_email(
    to_email: str, subject: str, html_body: str, text_body: Optional[str] = None
) -> bool:
    """
    Send an email using the configured backend.

    Returns True if successful, False otherwise.
    """
    config = get_email_config()
    backend = config["backend"]

    problem = sender_problem()
    if problem:
        logger.error("Email not sent: %s", problem)      # names the setting, never the recipient
        return False

    if backend == "console":
        return _send_console_email(to_email, subject, html_body)
    elif backend == "smtp":
        return _send_smtp_email(to_email, subject, html_body, text_body, config)
    elif backend == "sendgrid":
        return _send_sendgrid_email(to_email, subject, html_body, text_body, config)
    elif backend == "ses":
        return _send_ses_email(to_email, subject, html_body, text_body, config)
    else:
        logger.error(f"Unknown email backend: {backend}")
        return False


def _send_console_email(to_email: str, subject: str, html_body: str) -> bool:
    """Log email to console (for testing)."""
    logger.info(f"""
    ========================================
    EMAIL (Console Backend)
    ========================================
    To: {to_email}
    Subject: {subject}
    
    {html_body[:500]}...
    ========================================
    """)
    return True


def _send_smtp_email(
    to_email: str, subject: str, html_body: str, text_body: Optional[str], config: Dict
) -> bool:
    """Send email via SMTP."""
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"] = formataddr((config["from_name"], config["from_address"]))
        msg["To"] = to_email

        # Add plain text version (strip HTML if not provided)
        if text_body:
            part1 = MIMEText(text_body, "plain")
            msg.attach(part1)

        # Add HTML version
        part2 = MIMEText(html_body, "html")
        msg.attach(part2)

        # Send via SMTP
        with smtplib.SMTP(config["smtp_host"], config["smtp_port"], timeout=config.get("smtp_timeout", 20)) as server:
            if config["smtp_use_tls"]:
                server.starttls()
            if config["smtp_username"] and config["smtp_password"]:
                server.login(config["smtp_username"], config["smtp_password"])
            server.send_message(msg)

        logger.info(f"✓ Email sent via SMTP to {to_email}")
        return True

    except Exception as e:
        logger.error(f"Failed to send SMTP email: {e}", exc_info=True)
        return False


def _send_sendgrid_email(
    to_email: str, subject: str, html_body: str, text_body: Optional[str], config: Dict
) -> bool:
    """Send email via SendGrid API."""
    try:
        from sendgrid import SendGridAPIClient
        from sendgrid.helpers.mail import Mail, Email, To, Content

        message = Mail(
            from_email=Email(config["from_address"], config["from_name"]),
            to_emails=To(to_email),
            subject=subject,
            html_content=Content("text/html", html_body),
        )
        if text_body:
            message.add_content(Content("text/plain", text_body))

        sg = SendGridAPIClient(config["sendgrid_api_key"])
        response = sg.send(message)
        logger.info(f"SendGrid email sent to {to_email}, status={response.status_code}")
        return response.status_code in (200, 201, 202)
    except ImportError:
        logger.error("sendgrid package not installed. Run: pip install sendgrid")
        return False
    except Exception as e:
        logger.error(f"SendGrid send failed: {e}", exc_info=True)
        return False


def _send_ses_email(
    to_email: str, subject: str, html_body: str, text_body: Optional[str], config: Dict
) -> bool:
    """Send email via Amazon SES."""
    try:
        import boto3

        ses = boto3.client("ses", region_name=config["ses_region"])
        body = {"Html": {"Data": html_body, "Charset": "UTF-8"}}
        if text_body:
            body["Text"] = {"Data": text_body, "Charset": "UTF-8"}

        response = ses.send_email(
            Source=f"{config['from_name']} <{config['from_address']}>",
            Destination={"ToAddresses": [to_email]},
            Message={
                "Subject": {"Data": subject, "Charset": "UTF-8"},
                "Body": body,
            },
        )
        logger.info(f"SES email sent to {to_email}, MessageId={response['MessageId']}")
        return True
    except ImportError:
        logger.error("boto3 package not installed. Run: pip install boto3")
        return False
    except Exception as e:
        logger.error(f"SES send failed: {e}", exc_info=True)
        return False


# =============================================================================
# High-Level Email Functions
# =============================================================================


async def send_instant_deal_alert(
    user_email: str, deal_match: Dict, rule: Dict
) -> bool:
    """Send instant alert for a single deal match."""
    subject = f"🎯 Deal Alert: {rule.get('series_name', 'Comic')} #{rule.get('issue_number', '')}"
    html_body = render_instant_alert_html(deal_match, rule)

    return await send_email(user_email, subject, html_body)


async def send_hourly_digest(
    user_email: str, deal_matches: List[Dict], rules_map: Dict
) -> bool:
    """Send hourly digest of multiple deals."""
    if not deal_matches:
        logger.info(f"No deals for hourly digest to {user_email}")
        return True

    subject = f"📬 {len(deal_matches)} New Deal{'s' if len(deal_matches) > 1 else ''} - Hourly Digest"
    html_body = render_hourly_digest_html(deal_matches, rules_map)

    return await send_email(user_email, subject, html_body)


async def send_daily_digest(
    user_email: str, deal_matches: List[Dict], rules_map: Dict, stats: Dict
) -> bool:
    """Send daily summary digest."""
    subject = f"📊 Daily Deal Summary - {datetime.now().strftime('%b %d')}"
    html_body = render_daily_digest_html(deal_matches, rules_map, stats)

    return await send_email(user_email, subject, html_body)


# =============================================================================
# Exports
# =============================================================================

__all__ = [
    "send_instant_deal_alert",
    "send_hourly_digest",
    "send_daily_digest",
    "send_email",
]
