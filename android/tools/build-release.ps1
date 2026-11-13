# Builds the signed bundle (.aab) to upload to Google Play.
# Run:   powershell -ExecutionPolicy Bypass -File android\tools\build-release.ps1
# Needs: make-upload-key.ps1 run once, and pte.sourceUrl set in android\gradle.properties.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$tools = Join-Path $env:LOCALAPPDATA "PTE-Android"
$env:JAVA_HOME = Join-Path $tools "jdk-17.0.21+9"
$env:ANDROID_HOME = Join-Path $tools "sdk"

if (-not (Test-Path (Join-Path $root "keystore.properties"))) {
    throw "No keystore.properties. Run android\tools\make-upload-key.ps1 first."
}

# The password is asked here and passed to Gradle only through this process's environment.
$secure = Read-Host "Upload key password" -AsSecureString
$plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))
$env:PTE_STORE_PASSWORD = $plain
$env:PTE_KEY_PASSWORD = $plain
try {
    $gradle = Join-Path $tools "gradle-8.14.3\bin\gradle.bat"
    if (-not (Test-Path $gradle)) { $gradle = Join-Path $root "gradlew.bat" }
    Push-Location $root
    & $gradle --no-daemon clean bundleRelease --console=plain
    if ($LASTEXITCODE -ne 0) { throw "Build failed" }
} finally {
    Pop-Location
    Remove-Item Env:PTE_STORE_PASSWORD, Env:PTE_KEY_PASSWORD -ErrorAction SilentlyContinue
}

$aab = Join-Path $root "app\build\outputs\bundle\release\app-release.aab"
$version = (Select-String -Path (Join-Path $root "app\build.gradle.kts") -Pattern 'versionName = "(.+)"').Matches[0].Groups[1].Value
$outDir = Join-Path (Split-Path -Parent $root) "download"
New-Item -ItemType Directory -Force $outDir | Out-Null
$out = Join-Path $outDir "PDFTextEditor-$version.aab"
Copy-Item $aab $out -Force
$jar = Join-Path $env:JAVA_HOME "bin\jarsigner.exe"
& $jar -verify $out | Select-Object -Last 1
Write-Host "Upload this file in Play Console: $out"
