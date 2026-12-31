package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

func readPortal(root string, cfg configuration, state *patrolState) results {
	dir := runtimePath(root, cfg.RuntimeID)
	if !runtimeReady(dir) {
		return failAll("巡检运行环境缺失，请重新运行安装程序。")
	}
	input, err := json.Marshal(map[string]any{
		"supportsStatusDurationTime": true,
		"supportsStatusChangeTime":   true,
		"settings": map[string]any{
			"portal_url": cfg.PortalURL, "account": cfg.Account, "password": cfg.Password,
			"allow_http": true, "web_headers": cfg.WebHeaders,
		},
		"state": state.BrowserState,
	})
	if err != nil {
		return failAll("本地巡检配置读取失败。")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 100*time.Second)
	defer cancel()
	cmd := quietCommand(ctx, filepath.Join(dir, "node.exe"), filepath.Join(dir, "collector.mjs"), "--stdio-state")
	cmd.Dir = dir
	env := make([]string, 0, len(os.Environ())+1)
	for _, pair := range os.Environ() {
		key, _, _ := strings.Cut(pair, "=")
		if !strings.EqualFold(key, "PLAYWRIGHT_BROWSERS_PATH") && !strings.EqualFold(key, "NODE_OPTIONS") &&
			!strings.EqualFold(key, "DEBUG") && !strings.EqualFold(key, "PWDEBUG") {
			env = append(env, pair)
		}
	}
	cmd.Env = append(env, "PLAYWRIGHT_BROWSERS_PATH="+filepath.Join(dir, "browsers"))
	cmd.Stdin = bytes.NewReader(input)
	output, err := cmd.Output()
	if err != nil {
		return failAll("网页巡检未完成，请检查现场网络或登录状态。")
	}
	var response struct {
		Results results         `json:"results"`
		State   json.RawMessage `json:"state"`
	}
	if json.Unmarshal(output, &response) != nil {
		return failAll("网页巡检进程没有返回可读取的结果。")
	}
	if len(response.State) > 0 {
		state.BrowserState = response.State
	}
	return normalize(response.Results)
}

func pairComputer(root string, cfg *configuration, client workbenchClient) error {
	if cfg.Paired {
		return nil
	}
	if !tokenPattern.MatchString(cfg.PairingCode) {
		return errors.New("等待有效的工作台接入码。请打开巡检设置。")
	}
	computer, err := os.Hostname()
	if err != nil || strings.TrimSpace(computer) == "" {
		computer = "Windows 巡检电脑"
	}
	runes := []rune(computer)
	if len(runes) > 80 {
		computer = string(runes[:80])
	}
	err = client.enroll(context.Background(), *cfg, computer)
	if err != nil {
		if errors.Is(err, errUnauthorized) {
			cfg.PairingCode = ""
			_ = writeProtected(settingsPath(root), cfg)
		}
		return err
	}
	cfg.Paired, cfg.PairingCode = true, ""
	return writeProtected(settingsPath(root), cfg)
}

func flushQueue(root string, cfg *configuration, state *patrolState, client workbenchClient) {
	if err := pairComputer(root, cfg, client); err != nil {
		state.Status.Connection = err.Error()
		return
	}
	queue, err := queueEntries(root)
	if err != nil {
		state.Status.Connection = "无法读取本地待传记录。"
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 32*time.Second)
	defer cancel()
	state.Status.Connection = "工作台接入已授权。"
	for i, entry := range queue {
		if i >= 100 || ctx.Err() != nil {
			break
		}
		payload, err := readQueued(root, entry.Name())
		if err != nil {
			state.Status.Connection = "本地待上传记录无法读取，请检查巡检电脑的数据目录。"
			break
		}
		err = client.upload(ctx, *cfg, payload)
		if err != nil {
			state.Status.Connection = err.Error()
			if errors.Is(err, errUnauthorized) {
				cfg.Paired = false
				_ = writeProtected(settingsPath(root), cfg)
			}
			break
		}
		state.Status.Uploaded = time.Now()
		state.Status.Connection = "工作台已接收巡检数据。"
		if err := os.Remove(filepath.Join(queueDir(root), entry.Name())); err != nil {
			state.Status.Connection = "已上传，等待清理本地待传记录。"
			break
		}
	}
	if remaining, err := queueEntries(root); err == nil {
		state.Status.Queued = len(remaining)
	}
}

func poll(root string, manual bool) error {
	release, err := acquire(root, "poll", 0)
	if err != nil {
		return nil // An existing scheduled or manual run already owns the lock.
	}
	defer release()
	cfg, err := readConfig(root)
	if err != nil {
		return err
	}
	if !cfg.Enabled && !manual {
		return nil
	}
	state, err := readState(root)
	if err != nil {
		return err
	}
	client := newClient(workbench)
	queue, err := queueEntries(root)
	if err != nil {
		return err
	}
	if len(queue) >= maxQueue {
		flushQueue(root, &cfg, &state, client)
		queue, err = queueEntries(root)
		if err != nil {
			return err
		}
		if len(queue) >= maxQueue {
			state.Status.Connection = "本地待传记录已积压七天，请恢复工作台连接。"
			return writeProtected(statePath(root), state)
		}
	}
	if len(queue) != 0 {
		last := strings.TrimSuffix(queue[len(queue)-1].Name(), ".dat")
		if sequence, err := strconv.ParseInt(last, 10, 64); err == nil && sequence > state.Sequence {
			state.Sequence = sequence
		}
	}
	r := readPortal(root, cfg, &state)
	stamp := time.Now()
	c, newOffline := observe(&state, r)
	state.Sequence++
	state.Status.Checked, state.Status.Counts = stamp, c
	state.Status.Collection = collectionText(r)
	if err := enqueue(root, report{Sequence: state.Sequence, CapturedAt: stamp, results: r}); err != nil {
		state.Status.Connection = "本地巡检记录写入失败，请检查磁盘空间。"
		_ = writeProtected(statePath(root), state)
		return err
	}
	state.Status.Queued = len(queue) + 1
	if err := writeProtected(statePath(root), state); err != nil {
		return err
	}
	if cfg.Popup && newOffline > 0 {
		message := fmt.Sprintf("%s  新增离线 %d 个\r\n\r\n%s", stamp.Format("01月02日 15:04"), newOffline, countLines(c))
		_ = launch(executablePath(root, cfg.RuntimeID), "--popup", message)
	}
	flushQueue(root, &cfg, &state, client)
	return writeProtected(statePath(root), state)
}

func install(root string, previous, desired configuration) (configuration, error) {
	release, err := acquire(root, "poll", 120*time.Second)
	if err != nil {
		return previous, errors.New("上一轮巡检还在执行，请稍后重试。")
	}
	defer release()
	// Reload after taking the lock so a running poll cannot overwrite a newer token.
	if current, err := readConfig(root); err == nil {
		if current.Paired && desired.PairingCode == previous.PairingCode {
			desired.PairingCode = ""
		}
		previous = current
	}
	desired.PairingCode = normalizeToken(desired.PairingCode)
	desired.Token, desired.InstallationID = previous.Token, previous.InstallationID
	desired.Paired = previous.Paired
	if !tokenPattern.MatchString(desired.Token) || !tokenPattern.MatchString(desired.InstallationID) {
		desired.Token, err = randomToken()
		if err != nil {
			return previous, err
		}
		desired.InstallationID, err = randomToken()
		if err != nil {
			return previous, err
		}
		desired.Paired = false
	}
	if desired.PairingCode != "" && desired.PairingCode != previous.PairingCode {
		desired.Token, err = randomToken()
		if err != nil {
			return previous, err
		}
		desired.Paired = false
	}
	if desired.Paired {
		desired.PairingCode = ""
	} else if desired.PairingCode == "" {
		desired.PairingCode = previous.PairingCode
	}
	recheckLogin := desired.Password != ""
	if desired.Password == "" {
		desired.Password = previous.Password
	}
	if desired.Account == "" || desired.Password == "" {
		return previous, errors.New("请填写海康平台账号和密码。")
	}
	if !desired.Paired && !tokenPattern.MatchString(desired.PairingCode) {
		return previous, errors.New("请填写工作台的 Windows 接入码。")
	}
	if recheckLogin || desired.PortalURL != previous.PortalURL || desired.Account != previous.Account {
		state, err := readState(root)
		if err != nil {
			return previous, err
		}
		state.BrowserState = nil
		if err := writeProtected(statePath(root), state); err != nil {
			return previous, err
		}
	}
	desired.RuntimeID = runtimeID()
	if err := installRuntime(root, desired.RuntimeID); err != nil {
		return previous, fmt.Errorf("安装巡检运行环境失败。请确认磁盘空间足够。%w", err)
	}
	if err := installExecutable(root, desired.RuntimeID); err != nil {
		return previous, errors.New("无法复制巡检设置程序，请检查本机权限。")
	}
	if desired.Enabled == previous.Enabled && desired.RuntimeID == previous.RuntimeID && previous.Schedule != "" {
		desired.Schedule = previous.Schedule
	} else {
		if err := configureSchedule(root, &desired); err != nil {
			return previous, err
		}
	}
	if err := writeProtected(settingsPath(root), desired); err != nil {
		return previous, err
	}
	_ = desktopShortcut(executablePath(root, desired.RuntimeID))
	return desired, nil
}

func agentLoop(root string) {
	release, err := acquire(root, "loop", 0)
	if err != nil {
		return
	}
	defer release()
	for {
		cfg, err := readConfig(root)
		if err != nil || !cfg.Enabled || cfg.Schedule != "startup" {
			return
		}
		_ = poll(root, false)
		time.Sleep(cadence)
	}
}
