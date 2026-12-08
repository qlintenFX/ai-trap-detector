# Scanning Google Docs

Plain-text, Markdown and PDF exports of a Google Doc lose the text colors,
highlights and font sizes that reveal white-on-white or tiny-font traps. Scan the
raw **Google Docs API JSON** (`documents.get`) instead.

## 1. Get the document ID

From a URL such as `https://docs.google.com/document/d/<DOCUMENT_ID>/edit`, the
ID is the part between `/d/` and the next `/`.

## 2. Fetch the JSON and scan it

Ask for every tab (`includeTabsContent: true`); otherwise only the first tab is
returned and traps on other tabs are missed.

### With the `gws` CLI (macOS, Linux, Git Bash)

```bash
gws docs documents get --params '{"documentId":"<DOCUMENT_ID>","includeTabsContent":true}' \
  | python3 "<skill-dir>/scripts/scan_traps.py" --gdoc-json - --json
```

### With the `gws` CLI (Windows PowerShell)

PowerShell can strip double quotes from arguments passed to native programs, so
keep the JSON in a variable and save the response to a temporary file:

```powershell
$params = '{"documentId":"<DOCUMENT_ID>","includeTabsContent":true}'
$tmp = [System.IO.Path]::GetTempFileName()
gws docs documents get --params $params | Out-File -Encoding utf8 $tmp
python "<skill-dir>/scripts/scan_traps.py" --gdoc-json $tmp --json
Remove-Item $tmp
```

If the quotes still get stripped (Windows PowerShell 5.1), escape them as
`'{\"documentId\":\"<DOCUMENT_ID>\",\"includeTabsContent\":true}'`.

### With a saved API response

If the JSON came from `GET https://docs.googleapis.com/v1/documents/{documentId}?includeTabsContent=true`
or another tool:

```bash
python3 "<skill-dir>/scripts/scan_traps.py" --gdoc-json ./document.json --json
```

A `.json` file passed as a normal path is detected automatically when it has a
`documentId` and a `body` or `tabs` key.

## 3. No API access?

Ask the user to use **File > Download > Microsoft Word (.docx)** and scan the
`.docx`. It keeps text color, highlight, font size, comments, headers, footers and
footnotes. Do not use the plain-text, PDF or Markdown downloads.
