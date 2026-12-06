// Help in Settings (alpha plan M2.11): where a problem with a comic is reported, and the one support
// address when the server has one (GET /account-settings/capabilities). No address is made up.
import { Link } from 'react-router-dom';
import { useAccountCapabilities } from '../../hooks/useAccountCapabilities';

export function HelpCard() {
  const { supportEmail } = useAccountCapabilities();
  return <section className="settings-card" aria-label="Help"><div className="settings-status">HELP</div><h2>Help</h2>
    <p>If something looks wrong with a comic, open its result and press &ldquo;Report a problem&rdquo;. Your report goes to the person who runs GradeCast with that comic and its grading job attached, so you do not have to say which one it was.</p>
    <p><Link to="/history">Open your comics</Link></p>
    {supportEmail && <p>For anything else, write to <a href={`mailto:${supportEmail}`}>{supportEmail}</a>.</p>}
  </section>;
}
