package main

import (
	"archive/zip"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	_ "embed"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode/utf16"
	"unsafe"

	"github.com/go-ole/go-ole"
	"github.com/go-ole/go-ole/oleutil"
	"golang.org/x/sys/windows"
	"golang.org/x/sys/windows/registry"
)

//go:embed runtime.zip
var runtimeBundle []byte

//go:embed enrollment.json
var enrollmentJSON []byte

const appName = "聚成海康巡检.exe"
const autoRunName = "JuchengHikvisionPatrol"
const maxQueue = 5_040 // Seven days of two-minute samples.

func installationRoot() (string, error) {
	base, err := windows.KnownFolderPath(windows.FOLDERID_LocalAppData, 0)
	if err != nil {
		return "", errors.New("无法找到当前 Windows 用户的本地程序目录。")
	}
	dir := filepath.Join(base, "Jucheng", "Hikvision")
	return dir, os.MkdirAll(dir, 0700)
}

func dpapi(data []byte, decrypt bool) ([]byte, error) {
	if len(data) == 0 {
		return nil, errors.New("本地配置为空。")
	}
	in := windows.DataBlob{Size: uint32(len(data)), Data: &data[0]}
	var out windows.DataBlob
	var err error
	if decrypt {
		err = windows.CryptUnprotectData(&in, nil, nil, 0, nil, windows.CRYPTPROTECT_UI_FORBIDDEN, &out)
	} else {
		err = windows.CryptProtectData(&in, nil, nil, 0, nil, windows.CRYPTPROTECT_UI_FORBIDDEN, &out)
	}
	runtime.KeepAlive(data)
	if err != nil {
		return nil, errors.New("无法读取或保护当前 Windows 用户的巡检配置。")
	}
	defer windows.LocalFree(windows.Handle(uintptr(unsafe.Pointer(out.Data))))
	return bytes.Clone(unsafe.Slice(out.Data, int(out.Size))), nil
}

func moveFile(source, target string) error {
	a, err := windows.UTF16PtrFromString(source)
	if err != nil {
		return err
	}
	b, err := windows.UTF16PtrFromString(target)
	if err != nil {
		return err
	}
	return windows.MoveFileEx(a, b, windows.MOVEFILE_REPLACE_EXISTING|windows.MOVEFILE_WRITE_THROUGH)
}

func atomicFile(target string, data []byte) error {
	return copyFile(target, bytes.NewReader(data))
}

func copyFile(target string, from io.Reader) error {
	if err := os.MkdirAll(filepath.Dir(target), 0700); err != nil {
		return err
	}
	file, err := os.CreateTemp(filepath.Dir(target), ".patrol-*")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	_, result := io.Copy(file, from)
	if result == nil {
		result = file.Sync()
	}
	closeErr := file.Close()
	if result != nil {
		return result
	}
	if closeErr != nil {
		return closeErr
	}
	return moveFile(file.Name(), target)
}

func writeProtected(target string, value any) error {
	data, err := json.Marshal(value)
	if err != nil {
		return err
	}
	encrypted, err := dpapi(data, false)
	if err != nil {
		return err
	}
	return atomicFile(target, encrypted)
}

func readProtected(target string, value any) error {
	data, err := os.ReadFile(target)
	if err != nil {
		return err
	}
	decrypted, err := dpapi(data, true)
	if err != nil {
		return err
	}
	return json.Unmarshal(decrypted, value)
}

func settingsPath(root string) string { return filepath.Join(root, "settings.dat") }
func statePath(root string) string    { return filepath.Join(root, "state.dat") }
func runtimePath(root, id string) string {
	return filepath.Join(root, "runtime-"+id)
}
func executablePath(root, id string) string {
	return filepath.Join(root, "app-"+id, appName)
}

func readConfig(root string) (configuration, error) {
	var cfg configuration
	err := readProtected(settingsPath(root), &cfg)
	return cfg, err
}

func readState(root string) (patrolState, error) {
	var state patrolState
	err := readProtected(statePath(root), &state)
	if errors.Is(err, os.ErrNotExist) {
		err = nil
	}
	return state, err
}

func acquire(root, name string, timeout time.Duration) (func(), error) {
	file, err := os.OpenFile(filepath.Join(root, name+".lock"), os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		return nil, err
	}
	var overlap windows.Overlapped
	deadline := time.Now().Add(timeout)
	for {
		err = windows.LockFileEx(windows.Handle(file.Fd()),
			windows.LOCKFILE_EXCLUSIVE_LOCK|windows.LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, &overlap)
		if err == nil {
			return func() {
				_ = windows.UnlockFileEx(windows.Handle(file.Fd()), 0, 1, 0, &overlap)
				_ = file.Close()
			}, nil
		}
		if !errors.Is(err, windows.ERROR_LOCK_VIOLATION) || time.Now().After(deadline) {
			_ = file.Close()
			return nil, err
		}
		time.Sleep(200 * time.Millisecond)
	}
}

func runtimeID() string {
	hash := sha256.Sum256(runtimeBundle)
	return hex.EncodeToString(hash[:8])
}

func installRuntime(root, id string) error {
	dest := runtimePath(root, id)
	if runtimeReady(dest) {
		return nil
	}
	source, err := zip.NewReader(bytes.NewReader(runtimeBundle), int64(len(runtimeBundle)))
	if err != nil {
		return errors.New("安装包附带的运行环境无法读取，请重新接收安装包。")
	}
	stage, err := os.MkdirTemp(root, ".runtime-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(stage)
	for _, item := range source.File {
		relative := filepath.FromSlash(item.Name)
		safe := filepath.Clean(relative)
		if filepath.IsAbs(safe) || filepath.VolumeName(safe) != "" || safe == ".." ||
			strings.HasPrefix(safe, ".."+string(filepath.Separator)) || item.Mode()&os.ModeSymlink != 0 {
			return errors.New("安装包中存在无效的运行环境文件。")
		}
		target := filepath.Join(stage, safe)
		if item.FileInfo().IsDir() {
			if err := os.MkdirAll(target, 0700); err != nil {
				return err
			}
			continue
		}
		reader, err := item.Open()
		if err != nil {
			return err
		}
		err = copyFile(target, reader)
		reader.Close()
		if err != nil {
			return err
		}
	}
	if !runtimeReady(stage) {
		return errors.New("安装包缺少必要的网页巡检环境。")
	}
	if _, err := os.Stat(dest); err == nil {
		// A directory with this content-derived name can only be a previous incomplete install.
		if err := os.RemoveAll(dest); err != nil {
			return err
		}
	}
	return os.Rename(stage, dest)
}

func runtimeReady(dir string) bool {
	for _, name := range []string{"node.exe", "collector.mjs",
		"node_modules/playwright/package.json",
		"browsers/chromium_headless_shell-1234/chrome-headless-shell-win64/chrome-headless-shell.exe"} {
		info, err := os.Stat(filepath.Join(dir, filepath.FromSlash(name)))
		if err != nil || info.IsDir() || info.Size() == 0 {
			return false
		}
	}
	return true
}

func installExecutable(root, id string) error {
	target := executablePath(root, id)
	source, err := os.Executable()
	if err != nil {
		return err
	}
	if strings.EqualFold(source, target) {
		return nil
	}
	if sourceHash, err := fileHash(source); err == nil {
		if targetHash, err := fileHash(target); err == nil && sourceHash == targetHash {
			return nil
		}
	}
	file, err := os.Open(source)
	if err != nil {
		return err
	}
	defer file.Close()
	return copyFile(target, file)
}

func fileHash(filename string) (string, error) {
	file, err := os.Open(filename)
	if err != nil {
		return "", err
	}
	defer file.Close()
	hash := sha256.New()
	if _, err := io.Copy(hash, file); err != nil {
		return "", err
	}
	return hex.EncodeToString(hash.Sum(nil)), nil
}

func queueDir(root string) string { return filepath.Join(root, "outbox") }

func queueEntries(root string) ([]os.DirEntry, error) {
	list, err := os.ReadDir(queueDir(root))
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	queue := make([]os.DirEntry, 0, len(list))
	for _, entry := range list {
		if !entry.IsDir() && len(entry.Name()) == 24 && strings.HasSuffix(entry.Name(), ".dat") {
			if seq, err := strconv.ParseInt(strings.TrimSuffix(entry.Name(), ".dat"), 10, 64); err == nil && seq > 0 {
				queue = append(queue, entry)
			}
		}
	}
	return queue, nil
}

func enqueue(root string, payload report) error {
	data, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	var compressed bytes.Buffer
	writer := gzip.NewWriter(&compressed)
	if _, err := writer.Write(data); err != nil {
		return err
	}
	if err := writer.Close(); err != nil {
		return err
	}
	encrypted, err := dpapi(compressed.Bytes(), false)
	if err != nil {
		return err
	}
	return atomicFile(filepath.Join(queueDir(root), fmt.Sprintf("%020d.dat", payload.Sequence)), encrypted)
}

func readQueued(root, name string) (report, error) {
	var payload report
	data, err := os.ReadFile(filepath.Join(queueDir(root), name))
	if err != nil {
		return payload, err
	}
	plain, err := dpapi(data, true)
	if err != nil {
		return payload, err
	}
	reader, err := gzip.NewReader(bytes.NewReader(plain))
	if err != nil {
		return payload, err
	}
	defer reader.Close()
	err = json.NewDecoder(io.LimitReader(reader, 24*1024*1024+1)).Decode(&payload)
	return payload, err
}

func quietCommand(ctx context.Context, name string, args ...string) *exec.Cmd {
	cmd := exec.CommandContext(ctx, name, args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: windows.CREATE_NO_WINDOW}
	return cmd
}

func command(name string, args ...string) error {
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
	defer cancel()
	return quietCommand(ctx, name, args...).Run()
}

func taskCommand(args ...string) error {
	system, err := windows.GetSystemDirectory()
	if err != nil {
		return err
	}
	return command(filepath.Join(system, "schtasks.exe"), args...)
}

func launch(executable string, args ...string) error {
	cmd := exec.Command(executable, args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: windows.CREATE_NO_WINDOW}
	if err := cmd.Start(); err != nil {
		return err
	}
	return cmd.Process.Release()
}

func currentSID() (string, error) {
	info, err := windows.GetCurrentProcessToken().GetTokenUser()
	if err != nil {
		return "", err
	}
	return info.User.Sid.String(), nil
}

func taskName(sid string) string { return "Jucheng-Hikvision-" + sid }

func escape(value string) string {
	var output bytes.Buffer
	_ = xml.EscapeText(&output, []byte(value))
	return output.String()
}

func scheduledXML(sid, target string) string {
	start := time.Now().Add(time.Minute).Format("2006-01-02T15:04:05")
	return fmt.Sprintf(`<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
	  <RegistrationInfo><Description>聚成工作台一键报警无人值守</Description></RegistrationInfo>
  <Triggers>
    <TimeTrigger><Repetition><Interval>PT2M</Interval><StopAtDurationEnd>false</StopAtDurationEnd></Repetition><StartBoundary>%s</StartBoundary><Enabled>true</Enabled></TimeTrigger>
    <LogonTrigger><Enabled>true</Enabled><UserId>%s</UserId></LogonTrigger>
  </Triggers>
  <Principals><Principal id="Patrol"><UserId>%s</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT4M</ExecutionTimeLimit><Enabled>true</Enabled>
  </Settings>
  <Actions Context="Patrol"><Exec><Command>%s</Command><Arguments>--poll</Arguments></Exec></Actions>
</Task>`, start, escape(sid), escape(sid), escape(target))
}

func utf16XML(value string) []byte {
	encoded := utf16.Encode([]rune(value))
	output := make([]byte, 2+2*len(encoded))
	output[0], output[1] = 0xff, 0xfe
	for i, code := range encoded {
		binary.LittleEndian.PutUint16(output[2+2*i:], code)
	}
	return output
}

func startupEntry(target string, enable bool) error {
	key, _, err := registry.CreateKey(registry.CURRENT_USER,
		`Software\Microsoft\Windows\CurrentVersion\Run`, registry.SET_VALUE)
	if err != nil {
		return err
	}
	defer key.Close()
	if enable {
		return key.SetStringValue(autoRunName, `"`+target+`" --loop`)
	}
	err = key.DeleteValue(autoRunName)
	if errors.Is(err, registry.ErrNotExist) {
		return nil
	}
	return err
}

func configureSchedule(root string, cfg *configuration) error {
	sid, err := currentSID()
	if err != nil {
		return err
	}
	target := executablePath(root, cfg.RuntimeID)
	if !cfg.Enabled {
		_ = taskCommand("/Change", "/TN", taskName(sid), "/DISABLE")
		_ = startupEntry(target, false)
		cfg.Schedule = ""
		return nil
	}
	filename := filepath.Join(root, "task.xml")
	if err := atomicFile(filename, utf16XML(scheduledXML(sid, target))); err != nil {
		return err
	}
	defer os.Remove(filename)
	if taskCommand("/Create", "/TN", taskName(sid), "/XML", filename, "/F") == nil {
		_ = startupEntry(target, false)
		cfg.Schedule = "task"
		return nil
	}
	// Some restricted desktops permit ordinary user startup but disallow creating tasks.
	if err := startupEntry(target, true); err != nil {
		return errors.New("Windows 未允许设置后台巡检，请联系电脑管理员。")
	}
	cfg.Schedule = "startup"
	return nil
}

func startScheduled(root string, cfg configuration) error {
	target := executablePath(root, cfg.RuntimeID)
	if cfg.Schedule == "task" {
		sid, err := currentSID()
		if err == nil && taskCommand("/Run", "/TN", taskName(sid)) == nil {
			return nil
		}
		return launch(target, "--poll")
	}
	if cfg.Schedule == "startup" {
		return launch(target, "--loop")
	}
	return nil
}

func desktopShortcut(target string) error {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	desktop, err := windows.KnownFolderPath(windows.FOLDERID_Desktop, 0)
	if err != nil {
		return err
	}
	if err := ole.CoInitialize(0); err != nil {
		return err
	}
	defer ole.CoUninitialize()
	shell, err := oleutil.CreateObject("WScript.Shell")
	if err != nil {
		return err
	}
	defer shell.Release()
	dispatch, err := shell.QueryInterface(ole.IID_IDispatch)
	if err != nil {
		return err
	}
	defer dispatch.Release()
	value, err := oleutil.CallMethod(dispatch, "CreateShortcut", filepath.Join(desktop, "海康巡检设置.lnk"))
	if err != nil {
		return err
	}
	defer value.Clear()
	shortcut := value.ToIDispatch()
	if _, err := oleutil.PutProperty(shortcut, "TargetPath", target); err != nil {
		return err
	}
	if _, err := oleutil.PutProperty(shortcut, "WorkingDirectory", filepath.Dir(target)); err != nil {
		return err
	}
	_, err = oleutil.CallMethod(shortcut, "Save")
	return err
}

func openWorkbench() {
	verb, _ := windows.UTF16PtrFromString("open")
	address, _ := windows.UTF16PtrFromString(workbenchPage)
	_ = windows.ShellExecute(0, verb, address, nil, nil, 1)
}
