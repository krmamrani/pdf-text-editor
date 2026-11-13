# Creates the upload key that signs the bundles you send to Google Play.
# Run it once, yourself:   powershell -ExecutionPolicy Bypass -File android\tools\make-upload-key.ps1
# keytool asks for the password; it is never written to a file by this script.
# Back up the .jks file and its password. If you lose them, Google can reset the upload key,
# but that takes a support request and a few days.
param(
    [string]$KeyStore = (Join-Path $HOME "PDFTextEditor-upload.jks"),
    [string]$Alias = "upload"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot          # the android folder
$jdk = Join-Path $env:LOCALAPPDATA "PTE-Android\jdk-17.0.21+9"
$keytool = if (Test-Path "$jdk\bin\keytool.exe") { "$jdk\bin\keytool.exe" } else { "keytool" }

if (Test-Path $KeyStore) {
    Write-Host "A key store already exists at $KeyStore. Not overwriting it."
} else {
    Write-Host "Creating $KeyStore (valid 30 years). keytool will ask for a password and your name."
    & $keytool -genkeypair -v -keystore $KeyStore -alias $Alias -keyalg RSA -keysize 4096 -validity 10950
    if ($LASTEXITCODE -ne 0) { throw "keytool failed" }
}

$props = Join-Path $root "keystore.properties"
$path = $KeyStore -replace '\\', '/'
[IO.File]::WriteAllText($props, "storeFile=$path`nkeyAlias=$Alias`n")
Write-Host "Wrote $props (git ignores it). Now back up $KeyStore somewhere safe."
