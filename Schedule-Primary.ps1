param(
    [Parameter(Mandatory)][string]$Directory,
    [string]$At = '02:00',
    [string]$Python = 'python.exe',
    [switch]$Run
)
$ErrorActionPreference = 'Stop'
if (-not $Run) { $Directory = (Get-Item -LiteralPath $Directory).FullName }
$Python = (Get-Command $Python -CommandType Application | Select-Object -First 1).Source
$Script = Join-Path $PSScriptRoot 'backup_primary.py'
$Name = 'CVIT-Primary-' + (Get-FileHash (Join-Path $PSScriptRoot '.cvit-primary.json')).Hash.Substring(0,16)
$KeyFile = Join-Path $env:LOCALAPPDATA "$Name.dpapi"

function Invoke-CvitBackup([Security.SecureString]$Secret) {
    $OutputEncoding = [Text.UTF8Encoding]::new($false)
    $Credential = [PSCredential]::new('backup', $Secret)
    $Credential.GetNetworkCredential().Password | & $Python -X utf8 $Script backup $Directory --stdin
    if ($LASTEXITCODE -ne 0) { throw 'Backup failed. Check disk and CRM configuration.' }
}

if ($Run) {
    Invoke-CvitBackup (Get-Content -LiteralPath $KeyFile -Raw | ConvertTo-SecureString)
    exit 0
}

if ((Test-Path -LiteralPath $KeyFile) -or (Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue)) {
    throw "Existing schedule or password: $Name. Check Task Scheduler and $KeyFile."
}
$Trigger = New-ScheduledTaskTrigger -Daily -At ([datetime]::ParseExact($At, 'HH:mm', $null))
$Secret = Read-Host 'Archive password (12+ characters, store separately)' -AsSecureString
$Repeat = Read-Host 'Repeat password' -AsSecureString
if ([PSCredential]::new('a',$Secret).GetNetworkCredential().Password -cne [PSCredential]::new('b',$Repeat).GetNetworkCredential().Password) {
    throw 'Passwords differ'
}
Invoke-CvitBackup $Secret
$ArgsLine = '-NoProfile -NonInteractive -File "{0}" -Run -Directory "{1}" -Python "{2}"' -f $PSCommandPath,($Directory.TrimEnd([char]92) + "\."),$Python
$Action = New-ScheduledTaskAction -Execute (Get-Process -Id $PID).Path -Argument $ArgsLine -WorkingDirectory $PSScriptRoot
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$User = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$Principal = New-ScheduledTaskPrincipal -UserId $User -LogonType Interactive
$Secret | ConvertFrom-SecureString | Set-Content -LiteralPath $KeyFile -NoNewline
try {
    Register-ScheduledTask -TaskName $Name -Action $Action -Trigger $Trigger -Settings $Settings -Principal $Principal
} catch {
    Remove-Item -LiteralPath $KeyFile
    throw
}
