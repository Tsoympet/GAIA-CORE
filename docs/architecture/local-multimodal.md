# Local model, document and speech workflows

With GAIA installed, these commands run on demand without a server. They do
not pull models, start daemons, open devices, or send documents to a model.

```sh
gaia local status
gaia local ask "Plan a garden survey"
gaia local ingest examples/research-campaign/card-a.txt --output card-receipt.json
gaia local speak "The local garden report is ready." garden.wav
```

`status` separates observed runtime capabilities from GAIA's routing catalog.
`ask` checks the operator's Ollama daemon at `127.0.0.1:11434`, ignoring HTTP
proxy settings and redirects. A tag must advertise local architecture metadata
and text completion via `/api/show`; remote-backed aliases and embedding-only
models are not eligible. Older daemons without this metadata fail closed.
`ready_chat_models` means eligible to try, not loaded into GPU memory or
guaranteed to generate. The router rechecks the chosen tag before sending the
prompt. Use `--model TAG` to request a particular model. Unknown/ineligible
unregistered names are rejected. A known but unavailable model or unsuccessful
generation can result in `provider: local`, `deterministic: true`,
`local_fallback: true` and a reason, **not** a neural answer.

## What a receipt establishes

`ingest` consumes one regular file, not a directory or URL. Without `--output`
it prints the JSON receipt; with it the CLI creates a new file without
overwriting an existing one. The API returns the same receipt and does not
retain the upload, create memories, or index it. Keep the receipt and original
locally if later verification is needed. No private inputs are logged by
these handlers; the upload filename in the API URL may appear in access logs.

| Input | Extracted text and locator |
|---|---|
| `.txt`, `.md` | Strict UTF-8 (optional BOM); Markdown remains source text. CRLF/CR normalize to LF. One segment per line, including empty lines. |
| `.docx` | Transitional WordprocessingML main body only, including table paragraphs. Ordinary text runs, hyperlink labels, tabs and line breaks. Locator is the 1-based `w:p` ordinal in `word/document.xml`'s body. No relationship traversal, field execution, header/footer extraction, images or layout reconstruction. |

`source_sha256` covers **exact input bytes**. `extracted_sha256` covers UTF-8
text formed by joining ordered `segments[].text` with `\n`. `source_name`,
`source_bytes`, `format` and the versioned `extractor` identify the input and
interpretation. Digests provide traceability, not authenticity.

Limits: 1 MiB source, 262,144 extracted characters, 4,096 lines/paragraphs;
DOCX additionally allows 256 archive members, 2 MiB main XML and 65,536
elements. Only stored/deflated main XML is read; no archive files are unpacked.
Malformed archives, encrypted main parts, DTDs, binary text, unsupported
formats and empty extraction are errors, never guessed text. PDF, scanned
documents, spreadsheets, slides and OCR are not supported.

## Local API

Run `gaia serve` on the default loopback address, then:

```sh
curl -sS http://127.0.0.1:8000/local/status
curl -sS -H 'Content-Type: application/json' --data '{"message":"Plan a garden survey"}' \
  http://127.0.0.1:8000/chat
curl -sS -H 'Content-Type: application/octet-stream' \
  --data-binary @examples/research-campaign/card-a.txt \
  'http://127.0.0.1:8000/local/documents?name=card-a.txt'
curl -sS -H 'Content-Type: application/json' \
  --data '{"text":"The garden report is ready.","provider":"ffmpeg-flite"}' \
  http://127.0.0.1:8000/voice/synthesize
```

Speech requires an already installed `ffmpeg` built with the `flite` filter.
The response carries `status: speech` and base64 mono 16 kHz PCM WAV. The CLI
saves a new WAV only to the requested filename. The stock `kal` English voice
is neither a unique GAIA voice nor a clone. Text travels to FFmpeg in a
private temporary file, not in its command or filter string; it is removed
after processing. At most 500 characters, 60 seconds of output, and a
15-second render timeout. An explicit speech request fails on missing/broken
backend (API 503, CLI nonzero), never substituting a tone. The older default
still returns labeled text fallback; `synthetic-tone` is diagnostic audio.

No microphone capture, transcription, wake word, speaker playback, interruption
or full-duplex session is implemented here. Typed input at `/voice/transcribe`
is labeled `operator-text`, not recognized speech. There is no voice-model
export, biometric processing, vision, image interpretation or general audio
understanding. Those and a distinctive synthetic voice remain R7 work.
