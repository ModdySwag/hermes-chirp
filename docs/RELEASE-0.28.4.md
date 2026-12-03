# chirp 0.28.4: Save diagnostics and Export actually save

The Studio window is a WebView2 app, and pywebview cancels downloads unless it is told
otherwise. So the two buttons that hand you a file did nothing there: the toast said
"download started" and no file arrived. A normal browser tab was fine, which is why the
earlier tests missed it.

Both now ask the local server to write the file. It goes to your Downloads folder, or
beside settings.json if Downloads is not writable, and the toast names the full path.
Same behaviour in the Studio window and in a browser tab, and no download dialog.

- `POST /api/settings/export/save` writes the tagged settings export.
- `POST /api/diagnostics/save` writes the redacted diagnostics zip.

The File > Export and Tools > Save diagnostics menu items use the same path.

Tests: 197, including one that pins both files landing under a patched home directory.
