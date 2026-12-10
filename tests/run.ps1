$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)

# Prefer the py launcher with 3.14. CI runners expose the same interpreter as
# "python" instead, so fall back when the launcher is missing or has no 3.14.
$python = "py"
$pythonArgs = @("-3.14")
if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    $python = "python"
    $pythonArgs = @()
}
else {
    & py -3.14 -c "import sys" 2>$null
    if ($LASTEXITCODE -ne 0) {
        $python = "python"
        $pythonArgs = @()
    }
}

& $python @pythonArgs -m py_compile `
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
& $python @pythonArgs -m unittest discover -s tests -v
node --test tests\transfers.test.cjs tests\upload.test.cjs tests\downloads.test.cjs
