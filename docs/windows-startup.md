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

## Desktop shortcuts

This puts **Start Register** (which also opens the page) and **Stop Register** on
your desktop. Run it from the same folder:

```powershell
$dir = (Get-Location).Path
$shell = New-Object -ComObject WScript.Shell
foreach ($s in @(@("Start", 137), @("Stop", 131))) {
    $link = $shell.CreateShortcut("$([Environment]::GetFolderPath('Desktop'))\$($s[0]) Register.lnk")
    $link.TargetPath = "$dir\.venv\Scripts\pythonw.exe"
    $link.Arguments = "`"$dir\start_stop.pyw`" $($s[0].ToLower())"
    $link.WorkingDirectory = $dir
    $link.IconLocation = "$env:SystemRoot\System32\shell32.dll,$($s[1])"
    $link.Save()
}
```

Once stopped, it stays off until you start it or sign in again.

## Remove it

`Unregister-ScheduledTask -TaskName "Register Dashboard"`.
