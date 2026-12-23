[CmdletBinding()]
param([switch]$Launch)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Root

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
$form = New-Object System.Windows.Forms.Form
$form.Text = 'Bernardo - Configuracao e diagnostico'
$form.Size = New-Object System.Drawing.Size(780, 570)
$form.StartPosition = 'CenterScreen'
$form.MinimumSize = New-Object System.Drawing.Size(680, 500)
$form.BackColor = [System.Drawing.Color]::FromArgb(18,20,28)
$form.ForeColor = [System.Drawing.Color]::White
$form.TopMost = $true

$header = New-Object System.Windows.Forms.Label
$header.Text = 'Preparando o Bernardo'
$header.Font = New-Object System.Drawing.Font('Segoe UI',17,[System.Drawing.FontStyle]::Bold)
$header.Location = New-Object System.Drawing.Point(22,16)
$header.Size = New-Object System.Drawing.Size(720,36)
$form.Controls.Add($header)

$status = New-Object System.Windows.Forms.Label
$status.Text = 'Verificando dependencias...'
$status.Location = New-Object System.Drawing.Point(24,58)
$status.Size = New-Object System.Drawing.Size(720,24)
$status.ForeColor = [System.Drawing.Color]::FromArgb(90,190,255)
$form.Controls.Add($status)

$progress = New-Object System.Windows.Forms.ProgressBar
$progress.Location = New-Object System.Drawing.Point(24,88)
$progress.Size = New-Object System.Drawing.Size(720,14)
$progress.Style = 'Marquee'
$progress.MarqueeAnimationSpeed = 25
$form.Controls.Add($progress)

$logBox = New-Object System.Windows.Forms.RichTextBox
$logBox.Location = New-Object System.Drawing.Point(24,116)
$logBox.Size = New-Object System.Drawing.Size(720,290)
$logBox.Anchor = 'Top,Bottom,Left,Right'
$logBox.ReadOnly = $true
$logBox.BackColor = [System.Drawing.Color]::FromArgb(10,12,18)
$logBox.ForeColor = [System.Drawing.Color]::Gainsboro
$logBox.Font = New-Object System.Drawing.Font('Consolas',9)
$form.Controls.Add($logBox)

$errorTitle = New-Object System.Windows.Forms.Label
$errorTitle.Text = 'ERROS / DIAGNOSTICO'
$errorTitle.Location = New-Object System.Drawing.Point(24,416)
$errorTitle.Size = New-Object System.Drawing.Size(720,22)
$errorTitle.Anchor = 'Bottom,Left'
$errorTitle.ForeColor = [System.Drawing.Color]::FromArgb(255,105,105)
$errorTitle.Font = New-Object System.Drawing.Font('Segoe UI',9,[System.Drawing.FontStyle]::Bold)
$form.Controls.Add($errorTitle)

$errorBox = New-Object System.Windows.Forms.TextBox
$errorBox.Location = New-Object System.Drawing.Point(24,442)
$errorBox.Size = New-Object System.Drawing.Size(720,55)
$errorBox.Anchor = 'Bottom,Left,Right'
$errorBox.Multiline = $true
$errorBox.ReadOnly = $true
$errorBox.ScrollBars = 'Vertical'
$errorBox.BackColor = [System.Drawing.Color]::FromArgb(35,15,18)
$errorBox.ForeColor = [System.Drawing.Color]::FromArgb(255,170,170)
$errorBox.Text = 'Nenhum erro detectado.'
$form.Controls.Add($errorBox)

$closeButton = New-Object System.Windows.Forms.Button
$closeButton.Text = 'Fechar'
$closeButton.Location = New-Object System.Drawing.Point(654,510)
$closeButton.Size = New-Object System.Drawing.Size(90,28)
$closeButton.Anchor = 'Bottom,Right'
$closeButton.Enabled = $false
$closeButton.Add_Click({$form.Close()})
$form.Controls.Add($closeButton)
$form.Show()
[System.Windows.Forms.Application]::DoEvents()

function Say([string]$Message,[string]$Color='Cyan') {
  $status.Text=$Message
  $logBox.SelectionStart=$logBox.TextLength
  $logBox.SelectionColor=switch($Color) {
    'Red' {[System.Drawing.Color]::Salmon}
    'Green' {[System.Drawing.Color]::LightGreen}
    'Yellow' {[System.Drawing.Color]::Khaki}
    default {[System.Drawing.Color]::FromArgb(90,190,255)}
  }
  $logBox.AppendText(("[{0}] {1}`r`n" -f (Get-Date -Format 'HH:mm:ss'),$Message))
  $logBox.SelectionColor=$logBox.ForeColor
  $logBox.ScrollToCaret()
  [System.Windows.Forms.Application]::DoEvents()
}
function Show-Error([string]$Message) {
  $errorBox.Text=$Message
  $errorTitle.Text='ERRO ENCONTRADO - leia o diagnostico'
  $header.Text='Bernardo encontrou um problema'
  $status.Text='A configuracao foi interrompida.'
  $progress.Style='Blocks'; $progress.Value=0
  $closeButton.Enabled=$true
  [System.Windows.Forms.Application]::DoEvents()
}
function Refresh-Path {
  $m=[Environment]::GetEnvironmentVariable('Path','Machine')
  $u=[Environment]::GetEnvironmentVariable('Path','User')
  $env:Path=[Environment]::ExpandEnvironmentVariables("$m;$u")
  $env:Path += ";$env:LOCALAPPDATA\Programs\Python\Python313\Scripts;$env:LOCALAPPDATA\Programs\Python\Python313;$env:USERPROFILE\.local\bin;$env:APPDATA\npm;$env:ProgramFiles\nodejs"
}
function Confirm-Install([string]$Name) {
  $a=[System.Windows.Forms.MessageBox]::Show($form,"$Name nao foi encontrado.`r`nDeseja instalar agora?",'Bernardo - Dependencia',[System.Windows.Forms.MessageBoxButtons]::YesNo,[System.Windows.Forms.MessageBoxIcon]::Question)
  if($a -ne [System.Windows.Forms.DialogResult]::Yes){throw "Instalacao de $Name cancelada."}
}
function Install-Winget([string]$Id,[string]$Name) {
  if(-not (Get-Command winget -ErrorAction SilentlyContinue)){throw "winget ausente. Instale $Name manualmente e tente novamente."}
  Confirm-Install $Name
  Say "Instalando $Name..."
  & winget install --id $Id --exact --silent --accept-source-agreements --accept-package-agreements
  if($LASTEXITCODE -ne 0){throw "Falha na instalacao de $Name (winget $LASTEXITCODE)."}
  Refresh-Path
}
function Get-SafeHash([string]$Path) {
  if (Test-Path $Path) {
    return (Get-FileHash $Path -Algorithm SHA256).Hash
  }
  return 'missing'
}
function Format-ProcArg([string]$Arg) {
  if ($null -eq $Arg) { return '""' }
  if ($Arg.Length -eq 0) { return '""' }
  if ($Arg.StartsWith('"') -and $Arg.EndsWith('"')) { return $Arg }
  if ($Arg -match '[\s"]') {
    return '"' + ($Arg -replace '(\\*)"', '$1$1\"' -replace '(\\+)$', '$1$1') + '"'
  }
  return $Arg
}
function Start-LoggedProcess([string]$Exe,[string[]]$Arguments,[string]$Work,[string]$Out,[string]$Err,[string]$Label) {
  Remove-Item $Out,$Err -Force -ErrorAction SilentlyContinue
  $quotedArgs = @($Arguments | ForEach-Object { Format-ProcArg $_ })
  $p=Start-Process -FilePath $Exe -ArgumentList $quotedArgs -WorkingDirectory $Work -PassThru -WindowStyle Hidden -RedirectStandardOutput $Out -RedirectStandardError $Err
  $null=$p.Handle
  while(-not $p.HasExited) {
    foreach($f in @($Out,$Err)){
      if(Test-Path $f){
        $lines=Get-Content $f -Tail 3 -ErrorAction SilentlyContinue
        foreach($line in $lines){if($line -and $line -ne $script:lastShown){Say "$Label`: $line";$script:lastShown=$line}}
      }
    }
    [System.Windows.Forms.Application]::DoEvents()
    Start-Sleep -Milliseconds 350
    $p.Refresh()
  }
  if($p.ExitCode -ne 0){
    $detail=(Get-Content $Err -Raw -ErrorAction SilentlyContinue)
    if(-not $detail){$detail=(Get-Content $Out -Raw -ErrorAction SilentlyContinue)}
    throw "$Label falhou (codigo $($p.ExitCode)). $detail"
  }
}
function Download-File([string]$Url,[string]$OutFile,[string]$LogBase,[string]$Label,[int]$TimeoutSec=180) {
  Remove-Item $OutFile -Force -ErrorAction SilentlyContinue
  $curlExe = Get-Command curl.exe -ErrorAction SilentlyContinue
  $curlErr = $null
  if ($curlExe) {
    try {
      Start-LoggedProcess $curlExe.Source @('-fL','--retry','3','--retry-delay','2','--connect-timeout','15','--max-time',"$TimeoutSec",'-o',$OutFile,$Url) $Root "$LogBase.log" "$LogBase-error.log" $Label
      if ((Test-Path $OutFile) -and ((Get-Item $OutFile).Length -gt 0)) { return }
      $curlErr = 'Arquivo baixado veio vazio.'
    } catch {
      $curlErr = $_.Exception.Message
      Remove-Item $OutFile -Force -ErrorAction SilentlyContinue
      Say "Aviso: curl falhou em $Label ($curlErr). Tentando via PowerShell..." 'Yellow'
    }
  }
  try {
    Invoke-WebRequest -Uri $Url -OutFile $OutFile -UseBasicParsing -TimeoutSec $TimeoutSec
    if (-not (Test-Path $OutFile) -or ((Get-Item $OutFile).Length -le 0)) {
      throw 'Arquivo baixado veio vazio.'
    }
  } catch {
    Remove-Item $OutFile -Force -ErrorAction SilentlyContinue
    $extra = if ($curlErr) { " [curl: $curlErr]" } else { '' }
    throw "Falha ao baixar $Label ($($_.Exception.Message))$extra"
  }
}
try {
  try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
  Say 'Verificando Windows e dependencias...'
  if($env:OS -ne 'Windows_NT'){throw 'Esta versao requer Windows 10 ou 11.'}

  # O Python 3.12 e baixado pelo proprio uv, sem instalacao no Windows.
  Refresh-Path
  $uv=Get-Command uv -ErrorAction SilentlyContinue
  if(-not $uv){
    Confirm-Install 'uv - gerenciador de dependencias Python'
    Say 'Instalando uv...'
    Invoke-RestMethod 'https://astral.sh/uv/install.ps1' | Invoke-Expression
    Refresh-Path; $uv=Get-Command uv -ErrorAction SilentlyContinue
  }
  if(-not $uv){throw 'uv nao foi encontrado depois da instalacao.'}

  # Node.js >= 22.22 e npm >= 10 (nao falha se nao tiver permissao global para atualizar npm).
  Refresh-Path
  $nodeExe=$null
  foreach($candidate in @("$env:ProgramFiles\nodejs\node.exe","${env:ProgramFiles(x86)}\nodejs\node.exe","$env:LOCALAPPDATA\Programs\nodejs\node.exe")){
    if($candidate -and (Test-Path $candidate)){$nodeExe=$candidate;break}
  }
  $nodeCmd=Get-Command node -ErrorAction SilentlyContinue
  if(-not $nodeExe -and $nodeCmd){$nodeExe=$nodeCmd.Source}
  if(-not $nodeExe){Install-Winget 'OpenJS.NodeJS.LTS' 'Node.js';Refresh-Path;$nodeCmd=Get-Command node -ErrorAction SilentlyContinue;if($nodeCmd){$nodeExe=$nodeCmd.Source}}
  if(-not $nodeExe){throw 'Node.js foi instalado, mas node.exe nao foi localizado. Reinicie o Windows e tente novamente.'}
  $nodeDir=Split-Path -Parent $nodeExe
  if($env:Path -notlike "*$nodeDir*"){$env:Path="$nodeDir;$env:Path"}
  $npmCmd=Get-Command npm.cmd -ErrorAction SilentlyContinue
  if(-not $npmCmd){$npmPath=Join-Path $nodeDir 'npm.cmd';if(Test-Path $npmPath){$npmCmd=$npmPath}}
  if(-not $npmCmd){throw 'Node.js existe, mas npm.cmd nao foi encontrado.'}
  $npmExe=if($npmCmd -is [string]){$npmCmd}else{$npmCmd.Source}
  $nodeVer=(& $nodeExe --version 2>&1 | Out-String).Trim()
  if($nodeVer -notmatch '^v(\d+)\.(\d+)' -or [version]"$($Matches[1]).$($Matches[2])" -lt [version]'22.22'){throw "Versao Node.js nao suportada pelo projeto: $nodeVer (minimo v22.22)"}
  $npmVer=(& $npmExe --version 2>&1 | Out-String).Trim()
  if($npmVer -notmatch '^(\d+)\.' -or [int]$Matches[1] -lt 10){
    Say "Atualizando npm para versao 11 (atual: $npmVer)..." 'Yellow'
    & $npmExe install --global npm@11.19.0 2>&1 | Out-Null
    if($LASTEXITCODE -ne 0){
      Say "Aviso: nao foi possivel atualizar o npm globalmente. Continuando com npm $npmVer." 'Yellow'
    } else {
      $npmVer=(& $npmExe --version 2>&1 | Out-String).Trim()
    }
  }
  Say "Node.js $nodeVer e npm $npmVer detectados." 'Green'

  foreach($folder in @('models','voices','skills','logs')){New-Item -ItemType Directory -Force -Path (Join-Path $Root $folder)|Out-Null}

  # Motor llama.cpp que acompanha o projeto (sem Ollama obrigatorio).
  $llamaDir = Join-Path $Root 'llama'
  $llama = Join-Path $llamaDir 'llama-server.exe'
  if (-not (Test-Path $llama)) {
    Say 'llama-server.exe nao encontrado. Baixando o motor llama.cpp...' 'Yellow'
    New-Item -ItemType Directory -Force -Path $llamaDir | Out-Null
    $zipUrl = 'https://github.com/ggml-org/llama.cpp/releases/download/b13662/llama-b13662-bin-win-vulkan-x64.zip'
    $zipPath = Join-Path $env:TEMP 'llama-win-vulkan.zip'
    try {
      try {
        Download-File $zipUrl $zipPath (Join-Path $Root 'logs\llama-dl') 'llama.cpp' 300
      } catch {
        Say 'Link direto do llama.cpp indisponivel; buscando versao mais recente no GitHub...' 'Yellow'
        $latest = Invoke-RestMethod -Uri 'https://api.github.com/repos/ggml-org/llama.cpp/releases/latest' -Headers @{ 'User-Agent' = 'Bernardo-Setup' } -TimeoutSec 20
        $asset = $latest.assets | Where-Object { $_.name -match 'bin-win-vulkan-x64\.zip$' } | Select-Object -First 1
        if (-not $asset -or -not $asset.browser_download_url) { throw }
        $zipUrl = $asset.browser_download_url
        Download-File $zipUrl $zipPath (Join-Path $Root 'logs\llama-dl') 'llama.cpp' 300
      }
      Expand-Archive -Path $zipPath -DestinationPath $llamaDir -Force
      Remove-Item $zipPath -Force -ErrorAction SilentlyContinue
      # Localiza llama-server.exe mesmo se o ZIP extrair em subpasta com qualquer nome.
      $foundLlama = Get-ChildItem $llamaDir -Recurse -Filter 'llama-server.exe' | Select-Object -First 1
      if ($foundLlama -and $foundLlama.DirectoryName -ne $llamaDir) {
        Get-ChildItem $foundLlama.DirectoryName -Force | Move-Item -Destination $llamaDir -Force
        Remove-Item $foundLlama.DirectoryName -Recurse -Force -ErrorAction SilentlyContinue
      }
    } catch {
      Remove-Item $zipPath -Force -ErrorAction SilentlyContinue
      throw "Falha ao baixar o llama-server: $($_.Exception.Message). Baixe manualmente de $zipUrl e extraia em llama\"
    }
    if (-not (Test-Path $llama)) {
      throw 'Download concluido, mas llama-server.exe nao foi encontrado na pasta llama\. Verifique a extracao.'
    }
    Say 'Motor llama.cpp baixado com sucesso.' 'Green'
  }
  function Test-Llama {
    try {
      $p = Start-Process -FilePath $llama -ArgumentList '--version' -WorkingDirectory $llamaDir -PassThru -Wait -WindowStyle Hidden
      return $p.ExitCode -eq 0
    } catch {
      return $false
    }
  }
  if (-not (Test-Llama)) {
    Install-Winget 'Microsoft.VCRedist.2015+.x64' 'Microsoft Visual C++ Redistributable'
    if (-not (Test-Llama)) { throw 'O llama-server nao executa neste Windows. Reinicie o computador e tente novamente.' }
  }

  $appHome=Join-Path $env:LOCALAPPDATA 'Bernardo'
  New-Item -ItemType Directory -Force -Path $appHome|Out-Null
  $configSource=Join-Path $Root 'configs\ultron\config.toml'
  if(-not (Test-Path $configSource)){
    throw "Arquivo de configuracao ausente: $configSource"
  }
  $configPath=Join-Path $appHome 'config.toml'
  Copy-Item $configSource $configPath -Force
  $env:OPENJARVIS_HOME=$appHome
  $env:OPENJARVIS_CONFIG=$configPath

  # Verifica se os arquivos principais do backend estao presentes antes de iniciar.
  $pyprojectPath = Join-Path $Root 'pyproject.toml'
  $frontendPkgPath = Join-Path $Root 'frontend\package.json'
  $desktopEntry = Join-Path $Root 'src\ultron\ultron_desktop.py'
  $serverEntry = Join-Path $Root 'src\ultron\server\app.py'
  $pcControlEntry = Join-Path $Root 'src\ultron\server\pc_control.py'
  if(-not (Test-Path $pyprojectPath)){ throw "Arquivo ausente: $pyprojectPath" }
  if(-not (Test-Path $frontendPkgPath)){ throw "Arquivo ausente: $frontendPkgPath" }
  if(-not (Test-Path $desktopEntry)){ throw "Arquivo de inicializacao ausente: $desktopEntry" }
  if(-not (Test-Path $serverEntry)){ throw "Servidor ausente: $serverEntry" }
  if(-not (Test-Path $pcControlEntry)){ throw "Modulo de controle do PC ausente: $pcControlEntry" }

  # So reinstala quando as dependencias (ou a pasta do projeto) mudam:
  # reinstalar com o Bernardo aberto falha porque os arquivos estao em uso.
  $venvPython=Join-Path $Root '.venv\Scripts\python.exe'
  $pythonw=Join-Path $Root '.venv\Scripts\pythonw.exe'
  $stampFile=Join-Path $Root 'logs\install.stamp'
  $stamp=$Root
  foreach($f in @('uv.lock','pyproject.toml','frontend\package-lock.json','frontend\package.json')){
    $stamp+=';'+(Get-SafeHash (Join-Path $Root $f))
  }
  $installed=(Test-Path $venvPython) -and (Test-Path (Join-Path $Root 'frontend\node_modules')) -and (Test-Path $stampFile) -and ((Get-Content $stampFile -Raw).Trim() -eq $stamp)
  if(-not $installed){
    $uvArgs = @('sync','--python','3.12','--extra','desktop','--extra','ultron-desktop','--extra','browser')
    if (Test-Path (Join-Path $Root 'uv.lock')) {
      $uvArgs = @('sync','--frozen','--python','3.12','--extra','desktop','--extra','ultron-desktop','--extra','browser')
    } else {
      Say 'uv.lock ausente — executando uv sync sem --frozen...' 'Yellow'
    }
    Say 'Instalando dependencias Python (a primeira vez demora varios minutos)...'
    Start-LoggedProcess $uv.Source $uvArgs $Root (Join-Path $Root 'logs\uv.log') (Join-Path $Root 'logs\uv-error.log') 'Python'

    Say 'Instalando a interface...'
    $frontendDir = Join-Path $Root 'frontend'
    $npmOut = Join-Path $Root 'logs\npm.log'
    $npmErr = Join-Path $Root 'logs\npm-error.log'
    $frontendInstalled = $false
    if (Test-Path (Join-Path $frontendDir 'package-lock.json')) {
      try {
        Start-LoggedProcess $npmExe @('ci','--no-fund','--no-audit','--workspaces=false') $frontendDir $npmOut $npmErr 'Interface'
        $frontendInstalled = $true
      } catch {
        Say 'npm ci falhou (lockfile desatualizado ou conflito de workspace). Usando npm install...' 'Yellow'
      }
    }
    if (-not $frontendInstalled) {
      try {
        Start-LoggedProcess $npmExe @('install','--no-fund','--no-audit','--workspaces=false') $frontendDir $npmOut $npmErr 'Interface'
      } catch {
        Say 'npm install encontrou conflito de dependencias. Tentando com --legacy-peer-deps...' 'Yellow'
        Start-LoggedProcess $npmExe @('install','--no-fund','--no-audit','--workspaces=false','--legacy-peer-deps') $frontendDir $npmOut $npmErr 'Interface'
      }
    }
    Set-Content -Path $stampFile -Value $stamp -Encoding UTF8
  }

  # Garante que a interface compilada exista e esteja atualizada com frontend\src\.
  $staticIndex = Join-Path $Root 'src\ultron\server\static\index.html'
  $needBuild = -not (Test-Path $staticIndex)
  if (-not $needBuild) {
    try {
      $indexTime = (Get-Item $staticIndex).LastWriteTimeUtc
      $frontendDir = Join-Path $Root 'frontend'
      $latestSrc = Get-ChildItem (Join-Path $frontendDir 'src') -Recurse -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
      if ($latestSrc -and $latestSrc.LastWriteTimeUtc -gt $indexTime) {
        $needBuild = $true
      }
      foreach ($cfgFile in @('vite.config.ts','package.json','index.html')) {
        $cfgPath = Join-Path $frontendDir $cfgFile
        if ((Test-Path $cfgPath) -and ((Get-Item $cfgPath).LastWriteTimeUtc -gt $indexTime)) {
          $needBuild = $true
        }
      }
    } catch {}
  }
  if ($needBuild) {
    Say 'Atualizando a interface (compilando frontend)...'
    Start-LoggedProcess $npmExe @('run','build') (Join-Path $Root 'frontend') (Join-Path $Root 'logs\npm-build.log') (Join-Path $Root 'logs\npm-build-error.log') 'Build'
  }

  if(-not (Test-Path $venvPython)){
    throw 'python.exe nao foi encontrado no ambiente virtual (.venv\Scripts\python.exe).'
  }

  # Encerra instancia antiga do Bernardo antes de atualizar pacotes em .venv (evita DLL travada).
  $reuseCurrent = $false
  if ($Launch) {
    try {
      $curHealth = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/health' -TimeoutSec 1
      if ($curHealth.service -eq 'bernardo' -and [int]($curHealth.api_version) -ge 7) {
        $reuseCurrent = $true
      } elseif ($curHealth.service -eq 'bernardo') {
        Say 'Encerrando instancia antiga do Bernardo para aplicar atualizacoes...' 'Yellow'
        Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
          Where-Object { $_.CommandLine -like '*ultron.ultron_desktop*' } |
          ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Milliseconds 1000
      }
    } catch {}
  }

  # Modelos de voz (Whisper) baixados aqui, para o servidor nao travar ao abrir.
  $env:HF_HUB_DISABLE_SYMLINKS_WARNING = '1'
  $voiceStamp=Join-Path $Root 'logs\whisper-base.stamp'
  if(-not (Test-Path $voiceStamp)){
    $whisperTmp = Join-Path $env:TEMP 'bernardo-dl-whisper.py'
    try {
      Say 'Baixando o reconhecimento de voz em portugues (cerca de 145 MB, so na primeira vez)...'
      Set-Content -Path $whisperTmp -Encoding UTF8 -Value @(
        'import sys',
        'from faster_whisper import download_model as d',
        'try:',
        '    d("base")',
        'except Exception as e:',
        '    print("base falhou:", e, file=sys.stderr)',
        '    d("tiny")'
      )
      Start-LoggedProcess $venvPython @($whisperTmp) $Root (Join-Path $Root 'logs\voz.log') (Join-Path $Root 'logs\voz-error.log') 'Voz'
      Set-Content -Path $voiceStamp -Value 'ok'
    } catch {
      Say "Aviso: falha ao baixar Whisper ($($_.Exception.Message)). Continuando em modo offline." 'Yellow'
    } finally {
      Remove-Item $whisperTmp -Force -ErrorAction SilentlyContinue
    }
  }

  # Voz neural pt-BR masculina gratuita e redistribuivel (Piper CC0: pt_BR-faber-medium).
  $voicesDir = Join-Path $Root 'voices'
  $piperOnnx = Join-Path $voicesDir 'pt_BR-faber-medium.onnx'
  $piperJson = Join-Path $voicesDir 'pt_BR-faber-medium.onnx.json'
  # Remove downloads incompletos de tentativas anteriores.
  if ((Test-Path $piperOnnx) -and ((Get-Item $piperOnnx).Length -lt 10485760)) {
    Remove-Item $piperOnnx,$piperJson -Force -ErrorAction SilentlyContinue
  }
  $hasAnyPiper = [bool](Get-ChildItem $voicesDir -Filter '*.onnx' -Recurse -ErrorAction SilentlyContinue | Where-Object { $_.Length -ge 10485760 -and (Test-Path "$($_.FullName).json") })
  if (-not $hasAnyPiper) {
    try {
      Say 'Baixando voz masculina pt-BR offline (Piper Faber CC0, cerca de 63 MB, so na primeira vez)...'
      $baseUrl = 'https://huggingface.co/rhasspy/piper-voices/resolve/main/pt/pt_BR/faber/medium'
      $onnxUrl = "$baseUrl/pt_BR-faber-medium.onnx?download=true"
      $jsonUrl = "$baseUrl/pt_BR-faber-medium.onnx.json?download=true"
      Download-File $onnxUrl $piperOnnx (Join-Path $Root 'logs\piper-onnx') 'Voz-ONNX' 240
      Download-File $jsonUrl $piperJson (Join-Path $Root 'logs\piper-json') 'Voz-JSON' 45
      if (-not (Test-Path $piperOnnx) -or ((Get-Item $piperOnnx).Length -lt 10485760)) {
        throw 'Arquivo .onnx da voz veio incompleto.'
      }
      $null = Get-Content $piperJson -Raw | ConvertFrom-Json
      Say 'Voz pt_BR-faber-medium salva em voices\.' 'Green'
    } catch {
      Remove-Item $piperOnnx,$piperJson -Force -ErrorAction SilentlyContinue
      Say "Nao foi possivel baixar a voz pt-BR agora ($($_.Exception.Message)). Usando voz local do Windows com efeito metalico." 'Yellow'
    }
  }
  # Motor Piper portatil (piper.exe): evita erro de piper-phonemize no Python 3.12 Windows.
  $piperBinDir = Join-Path $voicesDir 'piper'
  $piperExe = Join-Path $piperBinDir 'piper.exe'
  $piperNestedExe = Join-Path $piperBinDir 'piper\piper.exe'
  if ((-not (Test-Path $piperExe)) -and (-not (Test-Path $piperNestedExe))) {
    $piperZip = Join-Path $env:TEMP 'piper-windows-amd64.zip'
    try {
      Say 'Baixando motor de voz offline Piper (Windows portatil, ~20 MB, so na primeira vez)...'
      $piperUrl = 'https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_windows_amd64.zip'
      try {
        Download-File $piperUrl $piperZip (Join-Path $Root 'logs\piper-bin') 'Piper-Bin' 240
      } catch {
        $latestPiper = Invoke-RestMethod -Uri 'https://api.github.com/repos/rhasspy/piper/releases/latest' -Headers @{ 'User-Agent' = 'Bernardo-Setup' } -TimeoutSec 20
        $asset = $latestPiper.assets | Where-Object { $_.name -eq 'piper_windows_amd64.zip' } | Select-Object -First 1
        if (-not $asset -or -not $asset.browser_download_url) { throw }
        Download-File $asset.browser_download_url $piperZip (Join-Path $Root 'logs\piper-bin') 'Piper-Bin' 240
      }
      New-Item -ItemType Directory -Force -Path $piperBinDir | Out-Null
      Expand-Archive -Path $piperZip -DestinationPath $piperBinDir -Force
      Remove-Item $piperZip -Force -ErrorAction SilentlyContinue
      $foundPiper = Get-ChildItem $piperBinDir -Recurse -Filter 'piper.exe' | Select-Object -First 1
      if ($foundPiper -and $foundPiper.DirectoryName -ne $piperBinDir) {
        Get-ChildItem $foundPiper.DirectoryName -Force | Move-Item -Destination $piperBinDir -Force
        Remove-Item $foundPiper.DirectoryName -Recurse -Force -ErrorAction SilentlyContinue
      }
      if (Test-Path $piperExe) {
        Say 'Motor Piper portatil instalado em voices\piper\.' 'Green'
      } else {
        throw 'piper.exe nao encontrado apos extracao.'
      }
    } catch {
      Remove-Item $piperZip -Force -ErrorAction SilentlyContinue
      Say "Aviso: nao foi possivel baixar o motor Piper agora ($($_.Exception.Message)). Voce pode instalar direto pelo app em Modo Voz > Configuracoes." 'Yellow'
    }
  }

  if(-not (Get-ChildItem (Join-Path $Root 'models') -Filter '*.gguf' -Recurse -ErrorAction SilentlyContinue)){
    Say 'Nenhum modelo .gguf em models\. O Bernardo abre mesmo assim; coloque o arquivo la quando quiser.' 'Yellow'
  }
  if($Launch){
    $env:PYTHONPATH = Join-Path $Root 'src'
    $launcher = if (Test-Path $pythonw) { $pythonw } else { $venvPython }
    if ($reuseCurrent) {
      Say 'Bernardo atualizado ja esta em execucao; abrindo interface...'
      Start-Process -FilePath 'http://127.0.0.1:8000'
    } else {
      Say 'Iniciando servidor local do Bernardo...'
      # Start-Process herda o ambiente; funciona com nomes de usuario acentuados.
      $proc = Start-Process -FilePath $launcher -ArgumentList '-m','ultron.ultron_desktop','--open' -WorkingDirectory $Root -PassThru
      $ready = $false
      for ($i = 0; $i -lt 40; $i++) {
        try {
          $resp = Invoke-WebRequest -Uri 'http://127.0.0.1:8000/health' -UseBasicParsing -TimeoutSec 1
          if ($resp.StatusCode -eq 200) { $ready = $true; break }
        } catch {}
        if ($proc.HasExited -and $proc.ExitCode -ne 0) { break }
        [System.Windows.Forms.Application]::DoEvents()
        Start-Sleep -Milliseconds 500
      }
      if (-not $ready) {
        $deskLog = Join-Path $appHome 'desktop.log'
        $tail = if (Test-Path $deskLog) { (Get-Content $deskLog -Tail 12 -ErrorAction SilentlyContinue) -join "`r`n" } else { 'desktop.log ainda nao foi criado.' }
        throw "O servidor do Bernardo nao respondeu em http://127.0.0.1:8000/health.`r`nLog ($deskLog):`r`n$tail"
      }
    }
  }
  Say 'Bernardo foi iniciado em http://127.0.0.1:8000' 'Green'
  Start-Sleep -Seconds 2
  $form.Close()
  exit 0
}catch{
  $detail=$_.Exception.Message
  Say $detail 'Red'
  Show-Error $detail
  while($form.Visible){[System.Windows.Forms.Application]::DoEvents();Start-Sleep -Milliseconds 100}
  exit 1
}
