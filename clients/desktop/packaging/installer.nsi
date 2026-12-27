Unicode true
RequestExecutionLevel user
ManifestDPIAware true
SetCompressor /SOLID lzma
SetDateSave off
Name "Penhin Code"
OutFile "${OUTPUT}"
InstallDir "$LOCALAPPDATA\Programs\Penhin Code"
!define APP "penhin-desktop.exe"
!define LINK "$SMPROGRAMS\Penhin Code.lnk"
!define REGKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPID}"
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "Penhin Code"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "FileDescription" "Penhin Code Setup"
VIAddVersionKey "LegalCopyright" "Copyright (c) 2026 penhin contributors"

!include "MUI2.nsh"
!include "FileFunc.nsh"
!include "StrFunc.nsh"
${Using:StrFunc} StrStr
!include "Win\COM.nsh"
!include "Win\Propkey.nsh"
!include "x64.nsh"
!define MUI_ICON "icon.ico"
!define MUI_UNICON "icon.ico"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_RUN "$INSTDIR\${APP}"
!define MUI_FINISHPAGE_RUN_NOTCHECKED
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"
!insertmacro MUI_LANGUAGE "SimpChinese"

LangString Busy ${LANG_ENGLISH} "Close Penhin Code before continuing."
LangString Busy ${LANG_SIMPCHINESE} "请先退出 Penhin Code 再继续。"

Function .onInit
    ${IfNot} ${RunningX64}
        Abort "Penhin Code requires Windows x64."
    ${EndIf}
    ReadRegStr $0 HKCU "${REGKEY}" "InstallLocation"
    ${If} $0 != ""
        StrCpy $INSTDIR "$0"
    ${EndIf}
FunctionEnd

; Associate Windows notifications with our Start menu shortcut.
Function StartMenuShortcut
    CreateShortcut "${LINK}" "$INSTDIR\${APP}"
    !insertmacro ComHlpr_CreateInProcInstance ${CLSID_ShellLink} ${IID_IShellLink} r0 ""
    ${If} $0 P<> 0
        ${IShellLink::SetPath} $0 '("$INSTDIR\${APP}")'
        ${IShellLink::SetWorkingDirectory} $0 '("$INSTDIR")'
        ${IUnknown::QueryInterface} $0 '("${IID_IPropertyStore}",.r1)'
        ${If} $1 P<> 0
            System::Call '*${SYSSTRUCT_PROPERTYKEY}(${PKEY_AppUserModel_ID})p.r2'
            System::Call '*(&w${NSIS_MAX_STRLEN} "${APPID}")p.r3'
            System::Call '*${SYSSTRUCT_PROPVARIANT}(${VT_LPWSTR},,p r3)p.r4'
            ${IPropertyStore::SetValue} $1 '($2,$4)'
            ${IPropertyStore::Commit} $1 ""
            System::Free $4
            System::Free $3
            System::Free $2
            ${IUnknown::Release} $1 ""
            ${IUnknown::QueryInterface} $0 '("${IID_IPersistFile}",.r1)'
            ${If} $1 P<> 0
                ${IPersistFile::Save} $1 '("${LINK}",1)'
                ${IUnknown::Release} $1 ""
            ${EndIf}
        ${EndIf}
        ${IUnknown::Release} $0 ""
    ${EndIf}
FunctionEnd

; During a silent update the old process may still be exiting.
!macro WaitForExit
    ${If} ${FileExists} "$INSTDIR\${APP}"
        begin_wait:
        StrCpy $1 40
        retry:
        ClearErrors
        FileOpen $0 "$INSTDIR\${APP}" a
        ${If} ${Errors}
            Sleep 250
            IntOp $1 $1 - 1
            IntCmp $1 0 0 retry retry
            MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "$(Busy)" /SD IDCANCEL IDRETRY begin_wait
            Abort
        ${EndIf}
        FileClose $0
    ${EndIf}
!macroend

Var Stage
Var Target

Function .onInstFailed
    ${If} $Stage != ""
        SetOutPath "$Target"
        RMDir /r "$Stage\new"
        RMDir "$Stage\old"
        RMDir "$Stage"
    ${EndIf}
FunctionEnd

; Swap only packaged top-level entries. Keep old files until all moves succeed.
Function ReplaceInstall
    StrCpy $INSTDIR "$Target"
    SetOutPath "$INSTDIR"
    !insertmacro WaitForExit
    Push ""
    FindFirst $0 $1 "$Stage\new\*"
    ${DoWhile} $1 != ""
        ${If} $1 != "."
        ${AndIf} $1 != ".."
            ${If} ${FileExists} "$INSTDIR\$1"
                Rename "$INSTDIR\$1" "$Stage\old\$1"
                IfErrors moved
            ${EndIf}
            Push $1
            Rename "$Stage\new\$1" "$INSTDIR\$1"
            IfErrors moved
        ${EndIf}
        FindNext $0 $1
    ${Loop}
    moved:
    FindClose $0
    ClearErrors
    RMDir "$Stage\new"
    ${If} ${Errors}
        ; A locked file or interrupted enumeration left part of the new package.
        ${Do}
            Pop $1
            ${IfThen} $1 == "" ${|} ${ExitDo} ${|}
            Rename "$INSTDIR\$1" "$Stage\new\$1"
            Rename "$Stage\old\$1" "$INSTDIR\$1"
        ${Loop}
        Abort
    ${EndIf}
    ${Do}
        Pop $1
    ${LoopUntil} $1 == ""
    ; Only the old uninstaller knows which stale dependencies belong to it.
    ExecWait '"$Stage\old\Uninstall.exe" /S _?=$Stage\old' $0
    Delete "$Stage\old\Uninstall.exe"
    RMDir "$Stage\old"
    RMDir "$Stage"
FunctionEnd

Section "Penhin Code"
    SetShellVarContext current
    ${If} ${FileExists} "$INSTDIR\installed.flag"
    ${AndIf} ${FileExists} "$INSTDIR\Uninstall.exe"
        ; Extract on the same volume before touching the working installation.
        StrCpy $Target "$INSTDIR"
        ClearErrors
        GetTempFileName $0 "$INSTDIR"
        ${IfThen} ${Errors} ${|} Abort ${|}
        Delete "$0"
        CreateDirectory "$0\old"
        ${IfThen} ${Errors} ${|} Abort ${|}
        StrCpy $Stage "$0"
        StrCpy $INSTDIR "$Stage\new"
    ${Else}
        ${GetParameters} $0
        ${GetOptions} "$0" "/UPDATE" $1
        ${IfNot} ${Errors}
            Abort
        ${EndIf}
        !insertmacro WaitForExit
    ${EndIf}
    ClearErrors
    SetOutPath "$INSTDIR"
    File /r "payload\*"
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    FileOpen $0 "$INSTDIR\installed.flag" w
    FileWrite $0 "${VERSION}"
    FileClose $0
    ${IfThen} ${Errors} ${|} Abort ${|}
    ${If} $Stage != ""
        Call ReplaceInstall
    ${EndIf}
    WriteRegStr HKCU "${REGKEY}" "DisplayName" "Penhin Code"
    WriteRegStr HKCU "${REGKEY}" "DisplayVersion" "${VERSION}"
    WriteRegStr HKCU "${REGKEY}" "DisplayIcon" "$INSTDIR\${APP}"
    WriteRegStr HKCU "${REGKEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKCU "${REGKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKCU "${REGKEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegDWORD HKCU "${REGKEY}" "NoModify" 1
    WriteRegDWORD HKCU "${REGKEY}" "NoRepair" 1
    Call StartMenuShortcut
    ; tauri-plugin-updater sends /S /UPDATE /R /ARGS for a quiet restart.
    ${GetParameters} $0
    ${GetOptions} "$0" "/R" $1
    ${IfNot} ${Errors}
        ; GetOptions strips quotes from a lone workspace path containing spaces.
        ${StrStr} $1 "$0" "/ARGS "
        StrCpy $1 "$1" "" 6
        Exec '"$INSTDIR\${APP}" $1'
    ${EndIf}
SectionEnd

Section "Uninstall"
    SetShellVarContext current
    !insertmacro WaitForExit
    Delete "${LINK}"
    DeleteRegKey HKCU "${REGKEY}"
    !include "uninstall.nsh"
    Delete "$INSTDIR\installed.flag"
    Delete "$INSTDIR\Uninstall.exe"
    RMDir "$INSTDIR"
SectionEnd
