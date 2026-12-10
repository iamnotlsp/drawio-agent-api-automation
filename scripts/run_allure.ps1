param(
    [string]$BaseUrl = "http://127.0.0.1:8091",
    [string]$GroupBuyBaseUrl = "http://127.0.0.1:8092",
    [string]$DrawioCallbackBaseUrl = "",
    [string]$MarkerExpression = "",
    [string]$PythonExecutable = "python",
    [string]$AllureExecutable = "allure"
)

$ErrorActionPreference = "Stop"

$pytestArguments = @(
    "-m", "pytest",
    "--base-url", $BaseUrl,
    "--group-buy-base-url", $GroupBuyBaseUrl,
    "--alluredir", "allure-results",
    "--clean-alluredir",
    "-v"
)

if (-not [string]::IsNullOrWhiteSpace($DrawioCallbackBaseUrl)) {
    $pytestArguments += @(
        "--drawio-callback-base-url",
        $DrawioCallbackBaseUrl
    )
}

if (-not [string]::IsNullOrWhiteSpace($MarkerExpression)) {
    $pytestArguments += @("-m", $MarkerExpression)
}

& $PythonExecutable @pytestArguments

$pytestExitCode = $LASTEXITCODE
$reportSecrets = @(
    $env:DASHSCOPE_API_KEY,
    $env:LANGFUSE_PUBLIC_KEY,
    $env:LANGFUSE_SECRET_KEY
) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object { $_.Trim() }
$utf8 = [System.Text.UTF8Encoding]::new($false)
if ($reportSecrets.Count -gt 0) {
    $reportExtensions = @(".json", ".txt", ".xml", ".properties")
    Get-ChildItem -LiteralPath "allure-results" -Recurse -File |
        Where-Object { $_.Extension -in $reportExtensions } | ForEach-Object {
            $original = [System.IO.File]::ReadAllText($_.FullName)
            $sanitized = $original
            foreach ($secret in $reportSecrets) {
                $sanitized = $sanitized.Replace($secret, "[REDACTED]")
            }
            if ($sanitized -cne $original) {
                [System.IO.File]::WriteAllText($_.FullName, $sanitized, $utf8)
            }
        }
}

& $AllureExecutable generate "allure-results" `
    --clean `
    --output "docs"

if ($LASTEXITCODE -ne 0) {
    throw "Allure generation failed with exit code: $LASTEXITCODE"
}

[System.IO.File]::WriteAllText(
    (Join-Path (Resolve-Path "docs") ".nojekyll"),
    "",
    $utf8
)

$escapedUserProfile = $env:USERPROFILE.Replace("\", "\\")

Get-ChildItem -LiteralPath "docs" `
    -Recurse `
    -Filter "*.json" | ForEach-Object {
        $content = [System.IO.File]::ReadAllText(
            $_.FullName
        )
        $sanitized = $content.Replace(
            $escapedUserProfile,
            "%USERPROFILE%"
        ).Replace(
            $env:USERPROFILE,
            "%USERPROFILE%"
        )

        if ($sanitized -ne $content) {
            [System.IO.File]::WriteAllText(
                $_.FullName,
                $sanitized,
            $utf8
            )
        }
    }

Write-Host "Allure report generated: docs/index.html"
if ($env:GITHUB_OUTPUT) {
    "ready=true" | Out-File -FilePath $env:GITHUB_OUTPUT -Encoding utf8 -Append
}

if ($pytestExitCode -ne 0) {
    throw "pytest failed with exit code: $pytestExitCode"
}
