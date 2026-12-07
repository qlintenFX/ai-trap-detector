# Scanning Google Docs

Plain-text and Markdown exports from Google Docs strip `foregroundColor`,
`backgroundColor`, and `fontSize`, which hides white-on-white and tiny-font traps.
Always fetch the raw **Google Docs API JSON** (`documents.get`) and pass it to
`scripts/scan_traps.py --gdoc-json`.

## Extract the Document ID

From a Google Docs URL:

```text
https://docs.google.com/document/d/<DOCUMENT_ID>/edit
```

## Option 1: Using the `gws` CLI (Recommended)

### macOS / Linux (bash / zsh)

```bash
gws docs documents get --params '{"documentId":"<DOCUMENT_ID>"}' \
  | python3 scripts/scan_traps.py --gdoc-json - --json
```

### Windows (PowerShell)

Save the JSON response to a temporary file or pass JSON via a PowerShell variable to
avoid quote stripping:

```powershell
$params = '{"documentId":"<DOCUMENT_ID>"}'
gws docs documents get --params $params | python scripts/scan_traps.py --gdoc-json - --json
```

If PowerShell 5.1 strips double quotes when invoking an external `.exe`, pass the
JSON via `--params` through a file or inspect the returned JSON before piping:

```powershell
$tmp = [System.IO.Path]::GetTempFileName()
gws docs documents get --params '{\"documentId\":\"<DOCUMENT_ID>\"}' > $tmp
python scripts/scan_traps.py --gdoc-json $tmp --json
Remove-Item $tmp -ErrorAction SilentlyContinue
```

## Option 2: Using a Saved Google Docs API JSON File

If you retrieved the document via the Google Docs REST API
(`GET https://docs.googleapis.com/v1/documents/{documentId}`) and saved it locally:

```bash
python3 scripts/scan_traps.py --gdoc-json ./document.json --json
```

Or pass the `.json` file directly — the scanner automatically detects Google Docs API
JSON objects containing both `"documentId"` and `"body"`:

```bash
python3 scripts/scan_traps.py ./document.json --json
```

## Fallback: Export as `.docx`

If raw Docs API JSON is unavailable, export the Google Doc as `.docx` (NOT `.txt`)
and scan the `.docx` file — `.docx` preserves text color, highlight shading, font size,
comments, headers/footers, and footnotes.
