# Queima de Arquivo X: instala tudo que o programa precisa DENTRO desta pasta, em runtime\.
# Nada vai para o Windows: apagar a pasta runtime\ desfaz tudo.
#   - Python 3.15.1 "embeddable" (oficial do python.org)
#   - pip, só para instalar as bibliotecas
#   - Playwright e as dependências dele (requirements-win.txt)
#   - Chromium, só se o Google Chrome não estiver instalado
# Cada download é conferido pelo checksum SHA-256 antes de ser usado.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$root  = $PSScriptRoot
$rt    = Join-Path $root "runtime"
$pyDir = Join-Path $rt "python"
$pyExe = Join-Path $pyDir "python.exe"

$PyUrl  = "https://www.python.org/ftp/python/3.15.1/python-3.15.1-embed-amd64.zip"
$PySha  = "352e232f25b5120508f11a6dfc1bd9076d3e70c30977d552a63338838c2ae8fb"
$PipUrl = "https://files.pythonhosted.org/packages/07/25/ee8c38ae72d66b844ce8eb9711ba905dba21ca1a8a0c960057c41cd23337/pip-26.3-py3-none-any.whl"
$PipSha = "f3b60b20ffaadd4415ed7957212a38ac63fa4c5fa375bd0f4a797777940fad13"

function Get-Checked($url, $dest, $sha) {
    Write-Host "Baixando $(Split-Path $url -Leaf)..."
    Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing
    $got = (Get-FileHash $dest -Algorithm SHA256).Hash.ToLower()
    if ($got -ne $sha) {
        Remove-Item $dest -Force
        throw "O arquivo baixado de $url não bate com o checksum esperado. Nada foi instalado."
    }
}

New-Item -ItemType Directory -Force $rt | Out-Null

if (-not (Test-Path $pyExe)) {
    $zip = Join-Path $rt "python.zip"
    Get-Checked $PyUrl $zip $PySha
    Expand-Archive $zip -DestinationPath $pyDir -Force
    Remove-Item $zip
    # Liga o "site" (para achar as bibliotecas) e põe a pasta do projeto no caminho do Python.
    $pth = Get-ChildItem $pyDir -Filter "python*._pth" | Select-Object -First 1
    $lines = (Get-Content $pth.FullName) -replace '^#\s*import site', 'import site'
    if ($lines -notcontains '..\..') { $lines = @('..\..') + $lines }
    Set-Content $pth.FullName $lines -Encoding ascii
}

$pipWhl = Join-Path $rt "pip-26.3-py3-none-any.whl"
if (-not (Test-Path $pipWhl)) { Get-Checked $PipUrl $pipWhl $PipSha }

Write-Host "Instalando as bibliotecas (Playwright)..."
& $pyExe "$pipWhl\pip" install --disable-pip-version-check --no-warn-script-location --require-hashes `
    -r (Join-Path $root "requirements-win.txt")
if ($LASTEXITCODE -ne 0) { throw "O pip não conseguiu instalar as bibliotecas." }

$chrome = @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LOCALAPPDATA) |
    Where-Object { $_ } | ForEach-Object { Join-Path $_ "Google\Chrome\Application\chrome.exe" } |
    Where-Object { Test-Path $_ } | Select-Object -First 1
if ($chrome) {
    Write-Host "Google Chrome encontrado: o programa usa ele (nada mais para baixar)."
} else {
    Write-Host "Google Chrome não encontrado: baixando o Chromium para runtime\browsers..."
    $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $rt "browsers"
    & $pyExe -m playwright install chromium
    if ($LASTEXITCODE -ne 0) { throw "Não consegui baixar o Chromium." }
}

& $pyExe -c "import playwright, x_cleaner; print('Tudo certo: Python', __import__('sys').version.split()[0])"
if ($LASTEXITCODE -ne 0) { throw "A instalação terminou, mas o teste final falhou." }
Write-Host ""
Write-Host "Pronto. Agora é só abrir o abrir-painel.bat."
