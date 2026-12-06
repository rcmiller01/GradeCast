Title: Privacy Notice
Version: 2026-11-11-draft4
Status: draft

# GradeCast alpha: Privacy Notice

DRAFT. Written by Claude on 10 November 2026 from what the software does on that date. It has not been reviewed by a lawyer and it is not in force. Sign-up stays closed while this file says "Status: draft" or still has a blank marked with double square brackets.

## Who is responsible

[[OWNER TO FILL: the person or company responsible for GradeCast, and a contact email]]

## What we keep

- Your email address, and your password as a one-way hash. We cannot read your password.
- The photos you upload, with the capture time stored in the photo if there is one. We reject location data sent with a capture.
- What the software found in your photos: the defects, the grade estimate and the comic it identified.
- Your corrections when you review a result, and the comics you add to your collection.
- Capture details your phone or browser reports, such as the capture plan and how each photo was framed.
- A model provider key, if you choose to save one. It is encrypted, and only its last four characters are ever shown. For a comic graded on your key we keep what the provider reported its model calls cost, so we can show it to you.
- What you write when you report a problem, with which comic it was about.
- A record of each email that told you a comic was ready or could not be graded: which comic it was for and whether it was sent. The record does not hold your address.
- Records needed to run the service: sign-in sessions, which invite code an account used, and how many of your included books are used.

## What we do with it

We use it to grade your books, show you the results and keep the service working and safe. We do not sell it and we do not use it for advertising.

## Who else receives it

- Model providers. To analyse a book, parts of your photos and the text describing them are sent through OpenRouter to the models we use (Google Gemini on 10 November 2026), and that text is also sent to a routing model. They receive the image regions and text, not your email address or account details. A comic graded on your own key is sent the same way under your own OpenRouter account, which keeps its own records under its own terms.
- Email delivery. Your email address goes to our email provider when we send you a confirm or reset link, or an email saying that a comic you uploaded is ready or could not be graded (you can turn those off in Settings). A problem report you send is emailed to our support address through the same provider, with your address so that we can answer: [[OWNER TO FILL: the email provider]]
- Network. Requests pass through Cloudflare on their way to us.
- Hosting. During the alpha the service runs on machines the owner controls.

## Training

We use your photos and corrections to improve our detectors only if you turn that on at sign-up or in Settings. It is off by default. Turning it off stops any further use from that moment. What was already exported for training while it was on is not recalled.

## Keeping and deleting

You can delete your account in Settings. That removes your photos, your graded books, your corrections, your collection, your saved key, your problem reports and your sign-in from the live system at once. What remains is a record that an account was deleted, which does not identify you. A problem report that was emailed to our support address stays in that mailbox until we delete it there.

If you had used any of your included books, we also keep a one-way code made from your email address, with the number of included books you used. It cannot be turned back into your address. It is there so that deleting an account and joining again does not renew the included books, and it is removed if you join again.

Backup copies and the copy kept on a second machine are not changed at that moment. They are kept for [[OWNER TO FILL: how long backups and the replica are kept, and how a deleted account is purged from them]]

## Security

Passwords are stored as hashes, saved keys are encrypted, and each account can reach only its own records. No system is perfectly secure. Tell us if you think something is wrong.

## Children

GradeCast is not for anyone under 18.

## Changes and contact

If this notice changes in a way that matters, we will ask you to accept the new version.

Questions or requests about your data: [[OWNER TO FILL: contact email]]
