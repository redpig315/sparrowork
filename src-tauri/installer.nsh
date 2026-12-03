; SparrowWork custom NSIS installer hooks.
; Kill leftover engine / app processes before install (upgrade) and uninstall;
; otherwise engine.exe keeps file handles and uninstall leaves files behind.
; Hook macro names are defined by Tauri's NSIS template.

!macro NSIS_HOOK_PREINSTALL
  nsExec::Exec 'taskkill /F /T /IM engine.exe'
  nsExec::Exec 'taskkill /F /T /IM sparrowwork.exe'
  Sleep 600
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  nsExec::Exec 'taskkill /F /T /IM engine.exe'
  nsExec::Exec 'taskkill /F /T /IM sparrowwork.exe'
  Sleep 600
!macroend
