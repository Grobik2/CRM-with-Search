param([int]$Port = 8000)
$ErrorActionPreference = "Stop"
$Python = (Get-Command python.exe).Source
$Account = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$Action = New-ScheduledTaskAction -Execute $Python -Argument "-m uvicorn app:app --host 0.0.0.0 --port $Port" -WorkingDirectory $PSScriptRoot
$Trigger = New-ScheduledTaskTrigger -AtStartup
$Settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$Credential = Get-Credential -UserName $Account -Message "Windows account for the CVIT CRM startup task"
Register-ScheduledTask -TaskName "CVIT CRM" -Action $Action -Trigger $Trigger -Settings $Settings -User $Credential.UserName -Password $Credential.GetNetworkCredential().Password
