Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(WScript.ScriptFullName)
command = "powershell.exe -NoLogo -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & root & "\scripts\bernardo-setup.ps1"" -Launch"
CreateObject("WScript.Shell").Run command, 0, False
