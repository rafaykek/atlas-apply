# Fill with Atlas Apply (Chrome extension)

Fills a job application form in **your own Chrome** with the answers, CV and cover letter Atlas Apply prepared. It
**never clicks Submit** and never touches a CAPTCHA. You check the form, complete any check, and submit it
yourself. One more click then records the submission in Atlas Apply, with a screenshot of the confirmation page.

Use it when a portal won't accept Atlas Apply's own browser (bot protection, sign-in walls, odd widgets), or when you
just want to submit yourself.

## Install (once)

1. In Atlas Apply, open **Settings → Browser extension** and click **Create token**. Copy the token; it is shown once.
2. In Chrome, open `chrome://extensions`, turn on **Developer mode**, click **Load unpacked** and pick this
   `extension` folder.
3. Click the extension's icon (pin it from the puzzle-piece menu), enter the Atlas Apply address
   (`http://localhost:8000`, or your Tailscale address if Atlas Apply runs on another machine) and paste the token.

## Use

1. Open the application form, e.g. click "Apply" on the posting.
2. Click the extension. It picks the prepared application that matches the page (by URL or job id). If nothing
   matches, choose one from the list.
3. Click **Fill this form**. The popup lists anything it couldn't fill, such as a question still unanswered in
   Atlas Apply or a field it couldn't find; do those yourself.
4. Check everything and click the portal's Submit button.
5. On the confirmation page, click **I submitted it: record in Atlas Apply**. Atlas Apply marks the application submitted,
   stores the page's confirmation text and a screenshot, and schedules the follow-up. If the page shows no
   confirmation message, the extension asks before recording it.

## What it can access

- **Atlas Apply:** only through the token, which you can revoke in Settings. The token can read prepared applications
  and their documents, and record a submission. It can't approve, submit, send or change anything else.
- **Pages:**
  - The tab you click the extension on, through Chrome's `activeTab`.
  - Frames on the common ATS domains listed in `manifest.json`, because forms are often embedded from them.
  - Another Atlas Apply address, only if you enter one. Chrome asks you first.

  Nothing runs on a page until you click the extension.

## Files

| File | What it does |
| --- | --- |
| `manifest.json` | MV3 manifest: permissions and host access |
| `background.js` | API calls with the token, injects the filler into every frame, captures the screenshot |
| `content.js` | the in-page filler, a port of `backend/app/automation/filler.py`; tested in `backend/tests/automation/test_extension_filler.py` |
| `popup.html` / `popup.js` / `popup.css` | connect, pick the application, fill, record |
