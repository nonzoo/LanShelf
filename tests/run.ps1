$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

py -3.14 -m py_compile `
    app.py `
    lanshelf\archives.py `
    lanshelf\auth.py `
    lanshelf\config.py `
    lanshelf\handler.py `
    lanshelf\mdns.py `
    lanshelf\pairing.py `
    lanshelf\server.py `
    lanshelf\transfers.py `
    lanshelf\uploads.py

node --check web\app.js
node --check web\downloads.js
node --check web\pairing.js
node --check web\transfers.js
node --check web\upload.js
py -3.14 -m unittest discover -s tests -v
node --test tests\transfers.test.cjs tests\upload.test.cjs tests\downloads.test.cjs
