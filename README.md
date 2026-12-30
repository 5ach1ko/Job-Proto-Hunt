NO MORE TAILORING RESUME ONE BY ONE, send your Job description, your resume, your rules, and your tailored resume will just be out like a pipeline.

# Job Proto Hunt

Created by [Jiawen Wang](https://github.com/5ach1ko).

Job Proto Hunt is a Windows desktop app for collecting job postings, comparing requirements with a resume, and tracking applications. It includes a Chromium extension for importing job search results from LinkedIn, SEEK Australia and Indeed Australia.

The job library runs locally in SQLite. You can add jobs, import email files, screen descriptions and track progress without an AI account. Applying for a job is a manual step.

## Start the desktop app

Use Windows 10 or 11 and a Python installation with Tkinter and SQLite. The desktop app uses the Python standard library. From the project folder, run the following in PowerShell.

```powershell
python -c "import tkinter, sqlite3"
python -B app.py
```

You can also double-click **Start.bat** if `python` is on your PATH. Keep `postcodes.csv`, `prompts` and `jd_extension` beside `app.py`. Use a writable folder. The database is created on first use.

To try the library offline, choose **Add job**, supply a posting URL, title, employer and location, then paste the job description (JD). Check the full-description box only after reviewing the text. Choose **Save and rescreen**. Select the job to see its screening reasons and change its application stage.

## Connect the browser extension

1. Open `edge://extensions` in Microsoft Edge or `chrome://extensions` in Chrome. Turn on **Developer mode**.
2. Choose **Load unpacked** and select the [jd_extension](jd_extension) folder containing `manifest.json`. Pin **Job Proto Hunt - Copy JD**.
3. In the desktop app, open **Browser import**. Keep this window open for the first connection.
4. Open a supported job search. Select a result and make sure its description is visible in the details pane.
5. Open the extension and choose **Import all jobs on this page**. Confirm the extension in the desktop app. Approval lasts for the current desktop run.
6. Follow progress on the page. Review failed or incomplete jobs in the library. Start another import manually after changing pages.

On a LinkedIn posting, the extension can copy the description to the clipboard. Review the text in **Get JD** before saving. Copying replaces the current clipboard contents. Automatic LinkedIn refresh uses Edge and may replace previously confirmed descriptions. Review the selection and warning before proceeding.

The receiver listens on `127.0.0.1:47631`. If a connection fails, close other copies of the app, restart this copy, reload the unpacked extension and refresh the results page. Keep the extension and desktop files from the same release. The optional **Enable launch protocol** action registers `jph-import://open` for the current Windows user. You can instead start the app manually.

Use the extension only where permitted. If a site requests sign-in or verification, finish that step in the browser. Site layout changes can affect extraction.

## Import job alerts

- **Import email** reads local `.eml` files. **Import folder** reads the selected directory without descending into subfolders.
- **Sync Gmail** is optional. Enable the Gmail API in your own Google Cloud project and create a desktop OAuth client. Keep the downloaded JSON outside this project. Enter your exact Gmail label names and use **Connect with JSON** to authorize in the browser.
- Google grants read-only access to the mailbox. The app queries the selected labels. **Forget account** clears the local Gmail authorization. Revoke the grant separately in your Google account if needed.

## Screen jobs and prepare documents

The screening rules focus on AI, data and analyst roles around Greater Melbourne and eligible remote roles in Australia. Location checks use Victorian localities and postcodes. Review ambiguous locations, experience requirements and work rights against the original posting.

1. Confirm the full description and leave the job at **Not applied**.
2. Select **Generate** and choose a resume, cover letter or both. Supply your own DOCX templates and rules. Rules can be DOCX, Markdown or UTF-8 text. A [basic writing guide](prompts/application.md) is included.
3. Choose a model for each document. Check the preview, job count, estimated calls and personal information before confirming. Batch generation can export Word files automatically, including drafts that still need review.
4. Verify every claim and review the layout. **Optimize** revises existing documents using separate rules. Keep your originals and output folder outside the repository.

**Word to PDF** requires desktop Microsoft Word and PowerShell on Windows. Page previews also need Poppler's `pdftoppm.exe` on PATH. Save any edits in Word before conversion.

### Optional model access

| Provider | Setup | Data and cost |
| --- | --- | --- |
| DeepSeek | Enter your own key in **Models & location**. Select **Check API & balance** to verify it. | Requests use the DeepSeek API and can incur charges. A successful manual check can cache the key. |
| Codex | Install the Codex CLI locally, sign in with ChatGPT and choose **Check Codex**. | Generation uses the signed-in account and its usage limits. The app does not fall back to a DeepSeek key. |

The desktop app checks its encrypted key cache before the optional `JPH_USERNAME_DEEPSEEK_API_KEY` environment variable. **Clear key** removes only that cache. An environment variable, if configured, remains available. **Request technical review** sends [REVIEW.md](REVIEW.md) to DeepSeek. It is separate from document generation.

## Local data and privacy

| Location | Contents |
| --- | --- |
| `data/jobs.sqlite3` | Jobs, descriptions, edits, queue state and processed message digests |
| `data/gmail.dpapi` | Gmail authorization encrypted for the current Windows user |
| `%LOCALAPPDATA%\Job Proto Hunt - username\` | Preferences, remembered paths and the optional Windows-encrypted API key cache |
| `logs/` and `data/jd-diagnostics.json` | Local diagnostics that can include job identifiers |
| Your output folder | Generated documents and application links |

The job database and exported documents are ordinary local files. Protect them as personal data. Model requests can include job descriptions, resume text, writing instructions and contact details. Inspect the actual preview before sending. Keep credentials, OAuth files, emails, databases, logs and personal documents out of version control. Review the staged file list and diff before every public push.

## Offline checks

Run the Python suite from the project folder. The extension checks use Node.js and mock browser fixtures.

```powershell
python -B -m unittest discover
node test_extension.js
node test_search_extension.js
node audit_filter46.js
```

The mock checks do not verify live accounts, paid model calls or current job-board layouts.

## Disclaimer

You use Job Proto Hunt at your own risk. The software is provided **as is**, without any express or implied warranty, including warranties of accuracy, reliability, merchantability, fitness for a particular purpose or non-infringement. It does not guarantee an interview, a job offer or any other outcome.

You are responsible for how you use the software, the information you share with third parties and every application you submit. Check generated documents for false or misleading claims, review permissions and service terms, and keep backups of your files. Third-party services may charge fees or restrict your account.

To the fullest extent permitted by applicable law, the authors, copyright holders and contributors accept no liability for any claim, loss or damage arising from the use, misuse, modification, distribution or inability to use this software. This includes loss of data, disclosure of personal information, account restrictions, service charges and lost opportunities, even if the possibility of such harm was known. Nothing in this disclaimer excludes rights or liabilities that cannot lawfully be excluded.

## License

Copyright © 2026 Jiawen Wang. Job Proto Hunt is free software distributed under the [GNU General Public License, version 3 only](LICENSE) (`GPL-3.0-only`). You may use, modify and redistribute it under those terms. If you distribute a modified version, mark your changes and their dates, preserve applicable notices and provide the corresponding source as required by the license. The separate terms for the postcode dataset are described below.

## Data attribution

The [Australian Postcodes dataset](https://github.com/matthewproctor/australianpostcodes) supplies the locality, postcode and SA4 data used by the location check. The [dataset publisher](https://www.matthewproctor.com/australian_postcodes) makes this dataset available under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).

Gemini and Claude port is under development
