; ============================================================================
; SmartSCADA 独立双版本后端 Windows 安装包脚本（Simulator / Real 完全隔离）
;
; 必需编译参数（由 build.py 传入，也可手工调用 makensis）：
;   -DEDITION=simulator|real
;   -DAPP_NAME="SmartSCADA 后端模拟版 (Sim)"
;   -DEXE_FILE=SCADA-Sim.exe
;   -DSRC_DIR=<包含 EXE_FILE 的目录>
;   -DOUT_FILE=<输出 Setup.exe 路径>
;   -DVERSION=<版本号，如 1.3.1091>
; 可选参数：
;   -DVI_VERSION=<四段式数字版本号，如 1.3.1091.0>
;   -DAPP_ID=SCADA-Sim|SCADA-Real
;   -DSHORTCUT_NAME=...
;   -DSTARTMENU_DIR=...
; ============================================================================

Unicode True
SetCompressor /SOLID lzma

!include "MUI2.nsh"
!include "LogicLib.nsh"

!ifndef EDITION
  !error "Missing required define: -DEDITION=simulator|real"
!endif
!ifndef SRC_DIR
  !error "Missing required define: -DSRC_DIR=<source directory>"
!endif
!ifndef OUT_FILE
  !error "Missing required define: -DOUT_FILE=<output installer path>"
!endif
!ifndef VERSION
  !define VERSION "0.0.0"
!endif
!ifndef VI_VERSION
  !define VI_VERSION "0.0.0.0"
!endif

!if "${EDITION}" == "simulator"
  !ifndef APP_ID
    !define APP_ID "SCADA-Sim"
  !endif
  !ifndef APP_NAME
    !define APP_NAME "SmartSCADA 后端模拟版 (Sim)"
  !endif
  !ifndef EXE_FILE
    !define EXE_FILE "SCADA-Sim.exe"
  !endif
  !ifndef SHORTCUT_NAME
    !define SHORTCUT_NAME "SCADA 模拟版"
  !endif
  !ifndef STARTMENU_DIR
    !define STARTMENU_DIR "SCADA-Sim"
  !endif
!else if "${EDITION}" == "real"
  !ifndef APP_ID
    !define APP_ID "SCADA-Real"
  !endif
  !ifndef APP_NAME
    !define APP_NAME "SmartSCADA 后端真实版 (Real)"
  !endif
  !ifndef EXE_FILE
    !define EXE_FILE "SCADA-Real.exe"
  !endif
  !ifndef SHORTCUT_NAME
    !define SHORTCUT_NAME "SCADA 真实版"
  !endif
  !ifndef STARTMENU_DIR
    !define STARTMENU_DIR "SCADA-Real"
  !endif
!else
  !error "Invalid -DEDITION='${EDITION}': expected 'simulator' or 'real'"
!endif

Name "${APP_NAME}"
OutFile "${OUT_FILE}"
InstallDir "$LOCALAPPDATA\Programs\${APP_ID}"
InstallDirRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}" "InstallLocation"
RequestExecutionLevel user
ShowInstDetails show
ShowUnInstDetails show

; 版本元数据
VIProductVersion "${VI_VERSION}"
VIAddVersionKey "ProductName" "${APP_NAME}"
VIAddVersionKey "CompanyName" "SmartSCADA"
VIAddVersionKey "FileDescription" "${APP_NAME} Installer"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "LegalCopyright" "SmartSCADA"

; MUI2 界面配置
!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_RUN "$INSTDIR\${EXE_FILE}"

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "SimpChinese"
!insertmacro MUI_LANGUAGE "English"

; ----------------------------------------------------------------------------
; 安装/卸载前仅停止本版本进程（绝不触碰另一版本）
; ----------------------------------------------------------------------------
!macro StopEditionProcesses
  DetailPrint "正在检查并停止运行中的 ${EXE_FILE}..."
  nsExec::ExecToLog '"$SYSDIR\taskkill.exe" /F /T /IM "${EXE_FILE}"'
  Pop $0
  nsExec::ExecToLog 'powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "$$dir = $\'$INSTDIR$\'.TrimEnd([char]92) + [char]92; Get-CimInstance Win32_Process -Filter \"Name=$\'scada-backend.exe$\'\" -ErrorAction SilentlyContinue | Where-Object { $$_.ExecutablePath -and $$_.ExecutablePath.StartsWith($$dir, [System.StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { Stop-Process -Id $$_.ProcessId -Force -ErrorAction SilentlyContinue }"'
  Pop $0
  Sleep 500
!macroend

Function .onInit
  SetShellVarContext current
FunctionEnd

Function un.onInit
  SetShellVarContext current
FunctionEnd

Section "MainSection" SecMain
  SectionIn RO
  SetShellVarContext current
  SetOutPath "$INSTDIR"

  !insertmacro StopEditionProcesses

  File "${SRC_DIR}\${EXE_FILE}"
  WriteUninstaller "$INSTDIR\uninstall.exe"

  ; 桌面快捷方式
  CreateShortcut "$DESKTOP\${SHORTCUT_NAME}.lnk" "$INSTDIR\${EXE_FILE}" "" "$INSTDIR\${EXE_FILE}" 0

  ; 开始菜单快捷方式
  CreateDirectory "$SMPROGRAMS\${STARTMENU_DIR}"
  CreateShortcut "$SMPROGRAMS\${STARTMENU_DIR}\${SHORTCUT_NAME}.lnk" "$INSTDIR\${EXE_FILE}" "" "$INSTDIR\${EXE_FILE}" 0
  CreateShortcut "$SMPROGRAMS\${STARTMENU_DIR}\卸载 ${SHORTCUT_NAME}.lnk" "$INSTDIR\uninstall.exe"

  ; 独立卸载注册表项（Sim 与 Real 互不覆盖）
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}" "DisplayName" "${APP_NAME}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}" "UninstallString" '"$INSTDIR\uninstall.exe"'
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}" "QuietUninstallString" '"$INSTDIR\uninstall.exe" /S'
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}" "DisplayIcon" "$INSTDIR\${EXE_FILE}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}" "Publisher" "SmartSCADA"
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}" "NoModify" 1
  WriteRegDWORD HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  SetShellVarContext current

  !insertmacro StopEditionProcesses

  Delete "$INSTDIR\${EXE_FILE}"
  Delete "$INSTDIR\uninstall.exe"

  Delete "$DESKTOP\${SHORTCUT_NAME}.lnk"
  Delete "$SMPROGRAMS\${STARTMENU_DIR}\${SHORTCUT_NAME}.lnk"
  Delete "$SMPROGRAMS\${STARTMENU_DIR}\卸载 ${SHORTCUT_NAME}.lnk"
  RMDir "$SMPROGRAMS\${STARTMENU_DIR}"

  ; 仅在目录为空时移除（保留用户 runtime 数据与配置，升级/重装不丢数据）
  RMDir "$INSTDIR"

  DeleteRegKey HKCU "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_ID}"
SectionEnd
