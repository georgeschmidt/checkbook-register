# Start with Windows

This runs the app in the background whenever you sign in. In PowerShell, from
the folder you installed it in:

```powershell
$dir = (Get-Location).Path
$action = New-ScheduledTaskAction -Execute "$dir\.venv\Scripts\pythonw.exe" `
    -Argument "`"$dir\start_dashboard.pyw`"" -WorkingDirectory $dir
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "Register Dashboard" `
    -Action $action -Trigger $trigger -Settings $settings
Start-ScheduledTask -TaskName "Register Dashboard"
```

If Windows says access is denied, run PowerShell as administrator.

Open <http://127.0.0.1:8770>. Errors go to `data\dashboard.log` in the data
folder.

After an update, restart it:

```powershell
Stop-ScheduledTask -TaskName "Register Dashboard"
Start-ScheduledTask -TaskName "Register Dashboard"
```

To remove it: `Unregister-ScheduledTask -TaskName "Register Dashboard"`.
