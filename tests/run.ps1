$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

py -3.14 -m py_compile `
    app.py `
    lanshelf\archives.py `
    lanshelf\auth.py `
    lanshelf\config.py `
    lanshelf\handler.py `
    lanshelf\pairing.py `
    lanshelf\request_log.py `
    lanshelf\server.py `
    lanshelf\transfers.py `
    lanshelf\uploads.py `
    desktop.py `
    lanshelf\desktop\__init__.py `
    lanshelf\desktop\__main__.py `
    lanshelf\desktop\app.py `
    lanshelf\desktop\context_menu.py `
    lanshelf\desktop\controller.py `
    lanshelf\desktop\firewall.py `
    lanshelf\desktop\instance.py `
    lanshelf\desktop\resources.py `
    lanshelf\desktop\settings.py `
    lanshelf\desktop\share_ipc.py `
    lanshelf\desktop\tray.py

node --check web\app.js
node --check web\downloads.js
node --check web\pairing.js
node --check web\transfers.js
node --check web\upload.js
py -3.14 -m unittest discover -s tests -v
node --test tests\transfers.test.cjs tests\upload.test.cjs tests\downloads.test.cjs
