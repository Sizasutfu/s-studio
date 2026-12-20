# build.ps1 - kill any running instance, clean dist, rebuild
Get-Process SStudio -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500
if (Test-Path .\dist\SStudio) {
    try {
        Remove-Item -Recurse -Force .\dist\SStudio
    } catch {
        Write-Warning "Could not delete dist\SStudio - is another process holding it?"
        throw
    }
}
pyinstaller --noconfirm SStudio.spec