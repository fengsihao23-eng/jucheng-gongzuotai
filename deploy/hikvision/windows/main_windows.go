package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/lxn/walk"
	. "github.com/lxn/walk/declarative"
	"github.com/lxn/win"
)

func statusText(root string) string {
	state, err := readState(root)
	if err != nil {
		return "巡检状态无法读取，请检查当前 Windows 用户的配置。"
	}
	s := state.Status
	if s.Checked.IsZero() {
		return "等待首次巡检。安装后将在后台自动执行。"
	}
	text := "最近巡检 " + s.Checked.Local().Format("01-02 15:04:05") + "\r\n" + countLines(s.Counts)
	if s.Collection != "" {
		text += "\r\n" + s.Collection
	}
	if !s.Uploaded.IsZero() {
		text += "\r\n最近上传 " + s.Uploaded.Local().Format("01-02 15:04:05")
	}
	if s.Connection != "" {
		text += "\r\n" + s.Connection
	}
	if s.Queued != 0 {
		text += fmt.Sprintf(" 待上传 %d 轮。", s.Queued)
	}
	return text
}

func manager(root string) error {
	var defaults bootstrap
	_ = json.Unmarshal(enrollmentJSON, &defaults)
	cfg, err := readConfig(root)
	installed := err == nil
	if !installed && !errors.Is(err, os.ErrNotExist) {
		return err
	}
	if installed {
		// A generic or refreshed installer clears routing headers from an older package.
		// The current site does not require them, and stale values can make every NMS
		// request fail while the workbench upload still succeeds.
		cfg.WebHeaders = defaults.WebHeaders
		if defaults.PortalURL != "" {
			cfg.PortalURL = defaults.PortalURL
		}
		if !cfg.Paired && defaults.PairingCode != "" {
			cfg.PairingCode = normalizeToken(defaults.PairingCode)
		}
	} else {
		cfg = configuration{
			PortalURL: defaults.PortalURL, PairingCode: defaults.PairingCode, WebHeaders: defaults.WebHeaders,
			Enabled: true, Popup: true,
		}
	}
	buttonText := "安装并开始巡检"
	if installed {
		buttonText = "保存巡检设置"
	}
	var window *walk.MainWindow
	var address, account, password, pairing *walk.LineEdit
	var enabled, popup *walk.CheckBox
	var state *walk.TextLabel
	var save, runNow *walk.PushButton
	busy := false

	saveSettings := func() {
		if busy {
			return
		}
		portal, err := portalAddress(address.Text())
		if err != nil {
			walk.MsgBox(window, "请检查登录地址", err.Error(), walk.MsgBoxIconWarning)
			return
		}
		desired := cfg
		desired.PortalURL, desired.Account, desired.Password = portal, strings.TrimSpace(account.Text()), password.Text()
		desired.PairingCode = normalizeToken(pairing.Text())
		desired.Enabled, desired.Popup = enabled.Checked(), popup.Checked()
		if desired.Account == "" || (desired.Password == "" && cfg.Password == "") {
			walk.MsgBox(window, "请填写平台账号", "请输入海康平台的账号和密码。", walk.MsgBoxIconWarning)
			return
		}
		if desired.PairingCode != "" && !tokenPattern.MatchString(desired.PairingCode) {
			walk.MsgBox(window, "接入码", fmt.Sprintf("接入码应为 43 位字母、数字或符号。当前输入 %d 位，请重新复制工作台生成的接入码。", len(desired.PairingCode)), walk.MsgBoxIconWarning)
			return
		}
		if !cfg.Paired && desired.PairingCode == "" && cfg.PairingCode == "" {
			walk.MsgBox(window, "需要接入码", "请在聚成工作台的一键报警无人值守页面生成接入码。", walk.MsgBoxIconWarning)
			return
		}
		busy = true
		save.SetEnabled(false)
		runNow.SetEnabled(false)
		_ = state.SetText("正在安装或核对运行环境，并配置 Windows 后台任务，请稍候…")
		original := cfg
		go func() {
			current, err := install(root, original, desired)
			if err == nil && current.Enabled {
				err = startScheduled(root, current)
			}
			window.Synchronize(func() {
				busy = false
				save.SetEnabled(true)
				if err != nil {
					_ = state.SetText("设置尚未完成。" + err.Error())
					walk.MsgBox(window, "巡检设置", err.Error(), walk.MsgBoxIconWarning)
					runNow.SetEnabled(installed)
					return
				}
				cfg, installed = current, true
				_ = save.SetText("保存巡检设置")
				_ = password.SetText("")
				_ = pairing.SetText("")
				runNow.SetEnabled(true)
				message := "设置已保存。"
				if current.Enabled {
					message = "设置已保存。每两分钟自动巡检，首次连接正在进行。"
				}
				_ = state.SetText(message)
			})
		}()
	}

	if err := (MainWindow{
		AssignTo: &window,
		Title:    "聚成工作台 · 一键报警无人值守",
		MinSize:  Size{Width: 530, Height: 470},
		Size:     Size{Width: 570, Height: 500},
		Font:     Font{Family: "Microsoft YaHei UI", PointSize: 10},
		Layout:   VBox{Margins: Margins{Left: 18, Top: 15, Right: 18, Bottom: 15}, Spacing: 10},
		Children: []Widget{
			Label{Text: "海康巡检电脑", Font: Font{Family: "Microsoft YaHei UI", PointSize: 16, Bold: true}},
			TextLabel{Text: "现场电脑读取设备状态，自动上传聚成工作台。首次安装请填写海康平台登录信息。", MinSize: Size{Width: 460}},
			Composite{Layout: Grid{Columns: 2, Spacing: 8}, Children: []Widget{
				Label{Text: "海康登录地址"}, LineEdit{AssignTo: &address, Text: cfg.PortalURL, CueBanner: "平台 HTTPS 或内网 HTTP 地址"},
				Label{Text: "海康账号"}, LineEdit{AssignTo: &account, Text: cfg.Account, MaxLength: 128},
				Label{Text: "海康密码"}, LineEdit{AssignTo: &password, PasswordMode: true, CueBanner: "首次必填，更新设置时留空保留"},
				Label{Text: "工作台接入码"}, LineEdit{AssignTo: &pairing, Text: cfg.PairingCode, PasswordMode: true, CueBanner: "已接入时留空，无需重复填写", MaxLength: 70},
			}},
			CheckBox{AssignTo: &enabled, Text: "登录 Windows 后每 2 分钟自动巡检", Checked: cfg.Enabled},
			CheckBox{AssignTo: &popup, Text: "发现新增离线时在这台电脑弹窗", Checked: cfg.Popup},
			Composite{Layout: HBox{MarginsZero: true, Spacing: 7}, Children: []Widget{
				PushButton{AssignTo: &save, Text: buttonText, OnClicked: saveSettings},
				PushButton{AssignTo: &runNow, Text: "立即巡检", Enabled: installed, OnClicked: func() {
					current, err := readConfig(root)
					if err == nil {
						err = launch(executablePath(root, current.RuntimeID), "--poll-now")
					}
					if err != nil {
						walk.MsgBox(window, "立即巡检", "请先完成安装和设置。", walk.MsgBoxIconWarning)
					} else {
						_ = state.SetText("已触发巡检，请稍候…")
					}
				}},
				PushButton{Text: "测试弹窗", OnClicked: func() {
					n := 1
					test := counts{&n, &n, &n}
					showPopup(root, "这是测试提醒。\r\n\r\n"+countLines(test), true)
				}},
				PushButton{Text: "打开工作台", OnClicked: openWorkbench},
			}},
			TextLabel{Text: "运行情况", Font: Font{Family: "Microsoft YaHei UI", PointSize: 11, Bold: true}},
			TextLabel{AssignTo: &state, Text: statusText(root), MinSize: Size{Width: 450, Height: 110}, TextColor: walk.RGB(42, 66, 103)},
		},
	}).Create(); err != nil {
		return err
	}
	window.Closing().Attach(func(canceled *bool, _ walk.CloseReason) {
		if busy {
			*canceled = true
		}
	})
	done := make(chan struct{})
	go func() {
		ticker := time.NewTicker(4 * time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-done:
				return
			case <-ticker.C:
				current := statusText(root)
				window.Synchronize(func() {
					if !busy && installed {
						_ = state.SetText(current)
					}
				})
			}
		}
	}()
	window.Run()
	close(done)
	return nil
}

func showPopup(root, text string, demo bool) {
	if !demo {
		cfg, err := readConfig(root)
		if err != nil || !cfg.Popup {
			return
		}
	}
	release, err := acquire(root, "popup", 0)
	if err != nil {
		return
	}
	defer release()
	var dialog *walk.Dialog
	var dismiss *walk.PushButton
	if err := (Dialog{
		AssignTo: &dialog, DefaultButton: &dismiss, CancelButton: &dismiss,
		Title: "海康巡检发现离线", FixedSize: true,
		Font:   Font{Family: "Microsoft YaHei UI", PointSize: 10},
		Layout: VBox{Margins: Margins{Left: 18, Right: 18, Top: 15, Bottom: 15}, Spacing: 12},
		Children: []Widget{
			Label{Text: "视频设备巡检提醒", Font: Font{Family: "Microsoft YaHei UI", PointSize: 15, Bold: true}},
			TextLabel{Text: text, MinSize: Size{Width: 365, Height: 100}},
			Composite{Layout: HBox{MarginsZero: true}, Children: []Widget{
				HSpacer{},
				PushButton{Text: "打开工作台", OnClicked: func() { openWorkbench(); dialog.Accept() }},
				PushButton{AssignTo: &dismiss, Text: "知道了", OnClicked: func() { dialog.Accept() }},
			}},
		},
	}).Create(nil); err != nil {
		walk.MsgBox(nil, "海康巡检提醒", text, walk.MsgBoxIconWarning|walk.MsgBoxTopMost)
		return
	}
	win.SetWindowPos(dialog.Handle(), win.HWND_TOPMOST, 0, 0, 0, 0, win.SWP_NOMOVE|win.SWP_NOSIZE)
	timer := time.AfterFunc(45*time.Second, func() {
		dialog.Synchronize(func() { dialog.Accept() })
	})
	defer timer.Stop()
	dialog.Run()
}

func localError(root string, err error) {
	if err == nil {
		return
	}
	// The log intentionally contains only local operational status and an error.
	path := filepath.Join(root, "巡检运行.log")
	if info, statErr := os.Stat(path); statErr == nil && info.Size() > 256*1024 {
		_ = moveFile(path, filepath.Join(root, "巡检运行-上期.log"))
	}
	if file, openErr := os.OpenFile(path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0600); openErr == nil {
		fmt.Fprintf(file, "%s 本地巡检未完成：%s\r\n", time.Now().Format(time.RFC3339), err.Error())
		_ = file.Close()
	}
}

func main() {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	root, err := installationRoot()
	if err != nil {
		walk.MsgBox(nil, "海康巡检", err.Error(), walk.MsgBoxIconError)
		return
	}
	if len(os.Args) > 1 {
		switch os.Args[1] {
		case "--poll":
			localError(root, poll(root, false))
			return
		case "--poll-now":
			localError(root, poll(root, true))
			return
		case "--loop":
			agentLoop(root)
			return
		case "--popup":
			if len(os.Args) == 3 {
				showPopup(root, os.Args[2], false)
			}
			return
		}
	}
	if err := manager(root); err != nil {
		walk.MsgBox(nil, "海康巡检", err.Error(), walk.MsgBoxIconError)
	}
}
