<#
  Cria as tarefas do GLPI IA no Agendador de Tarefas do Windows.

  Rode no PowerShell COMO ADMINISTRADOR, dentro da pasta do projeto:
      powershell -ExecutionPolicy Bypass -File .\criar_tarefas.ps1

  Tarefas criadas (pasta "GLPI IA" no Agendador):
    - Ollama  : sobe o Ollama ao iniciar o Windows, mesmo sem ninguém logado
    - Busca   : sobe a página de busca 1 minuto após iniciar o Windows
    - Indexar : atualiza o índice nos horários abaixo

  Pode rodar de novo quando quiser: as tarefas são recriadas com as novas configurações.
#>

# Horários da indexação (formato HH:mm)
$HorariosIndexacao = @("12:00", "19:00")

$ErrorActionPreference = "Stop"
$Pasta = $PSScriptRoot
$PastaTarefas = "\GLPI IA\"

# --- verificações ---
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Write-Host "Abra o PowerShell como administrador e rode o script de novo." -ForegroundColor Red
    exit 1
}
foreach ($arquivo in @("iniciar_busca.bat", "indexar.bat", "config.ini", ".venv\Scripts\python.exe")) {
    if (-not (Test-Path (Join-Path $Pasta $arquivo))) {
        Write-Host "Não encontrei $arquivo em $Pasta. Conclua a instalação do docs/GUIA.md antes." -ForegroundColor Red
        exit 1
    }
}
$ollama = (Get-Command ollama -ErrorAction SilentlyContinue).Source
if (-not $ollama) { $ollama = Join-Path $env:LOCALAPPDATA "Programs\Ollama\ollama.exe" }
if (-not (Test-Path $ollama)) {
    Write-Host "Não encontrei o ollama.exe. O Ollama está instalado neste usuário?" -ForegroundColor Red
    exit 1
}

# --- usuário que vai executar as tarefas (o mesmo que instalou o Ollama) ---
Write-Host "Informe a senha do usuário que vai executar as tarefas (o mesmo que instalou o Ollama)."
$cred = Get-Credential -UserName "$env:USERDOMAIN\$env:USERNAME" -Message "Usuário que executará as tarefas do GLPI IA"
if (-not $cred) { Write-Host "Cancelado."; exit 1 }
$usuario = $cred.UserName
$senha = $cred.GetNetworkCredential().Password

function Registrar($nome, $acao, $gatilhos, $config) {
    Register-ScheduledTask -TaskName $nome -TaskPath $PastaTarefas -Action $acao -Trigger $gatilhos `
        -Settings $config -User $usuario -Password $senha -RunLevel Highest -Force | Out-Null
    Write-Host "  Tarefa criada: $PastaTarefas$nome" -ForegroundColor Green
}

# Serviços contínuos: sem limite de tempo e reiniciam sozinhos se caírem
$configContinua = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew

Write-Host "Criando tarefas..."

# 1) Ollama
$gatilhoOllama = New-ScheduledTaskTrigger -AtStartup
Registrar "Ollama" (New-ScheduledTaskAction -Execute $ollama -Argument "serve") $gatilhoOllama $configContinua

# 2) Página de busca (1 minuto depois, para o Ollama já estar no ar)
$gatilhoBusca = New-ScheduledTaskTrigger -AtStartup
$gatilhoBusca.Delay = "PT1M"
$acaoBusca = New-ScheduledTaskAction -Execute (Join-Path $Pasta "iniciar_busca.bat") -WorkingDirectory $Pasta
Registrar "Busca" $acaoBusca $gatilhoBusca $configContinua

# 3) Indexação nos horários definidos
$gatilhosIndexar = $HorariosIndexacao | ForEach-Object { New-ScheduledTaskTrigger -Daily -At $_ }
$configIndexar = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Hours 3) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew
$acaoIndexar = New-ScheduledTaskAction -Execute (Join-Path $Pasta "indexar.bat") -WorkingDirectory $Pasta
Registrar "Indexar" $acaoIndexar $gatilhosIndexar $configIndexar

# --- evita duas cópias do Ollama quando alguém fizer login ---
$atalho = Join-Path ([Environment]::GetFolderPath("Startup")) "Ollama.lnk"
if (Test-Path $atalho) {
    $backup = Join-Path $Pasta "Ollama.lnk.backup"
    Move-Item $atalho $backup -Force
    Write-Host "  Ollama removido da inicialização do login (atalho guardado em $backup)." -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Pronto. Para começar a usar agora, sem reiniciar:" -ForegroundColor Cyan
Write-Host "  1. Feche a janela onde a página de busca está rodando (se estiver aberta)."
Write-Host "  2. Rode:  Start-ScheduledTask -TaskPath '$PastaTarefas' -TaskName 'Busca'"
Write-Host "Na próxima reinicialização, tudo sobe sozinho."
Write-Host "Indexação agendada para: $($HorariosIndexacao -join ', ')"
