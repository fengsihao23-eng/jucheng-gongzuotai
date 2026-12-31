package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"time"
	"unicode"
)

const workbench = "https://juchengcc.com"
const workbenchPage = workbench + "/technical-orders/hikvision"
const collectorAPI = "/api/v1/technical-orders/hikvision/collector"
const cadence = 2 * time.Minute

var tokenPattern = regexp.MustCompile("^[A-Za-z0-9_-]{43}$")
var errUnauthorized = errors.New("巡检电脑接入授权无效，请在工作台重新生成接入码。")

func normalizeToken(value string) string {
	return strings.Map(func(r rune) rune {
		if unicode.IsSpace(r) || r == '\u200b' || r == '\ufeff' {
			return -1
		}
		return r
	}, value)
}

type bootstrap struct {
	PortalURL   string            `json:"portal_url"`
	PairingCode string            `json:"pairing_code"`
	WebHeaders  map[string]string `json:"web_headers"`
}

type configuration struct {
	PortalURL      string            `json:"portal_url"`
	Account        string            `json:"account"`
	Password       string            `json:"password"`
	WebHeaders     map[string]string `json:"web_headers"`
	PairingCode    string            `json:"pairing_code"`
	Token          string            `json:"token"`
	InstallationID string            `json:"installation_id"`
	RuntimeID      string            `json:"runtime_id"`
	Paired         bool              `json:"paired"`
	Enabled        bool              `json:"enabled"`
	Popup          bool              `json:"popup"`
	Schedule       string            `json:"schedule"`
}

type device struct {
	Code               string `json:"code"`
	Name               string `json:"name"`
	Region             string `json:"region"`
	IP                 string `json:"ip"`
	Online             string `json:"online"`
	Recording          string `json:"recording"`
	CollectedAt        string `json:"collectedAt"`
	StatusDurationTime string `json:"statusDurationTime,omitempty"`
	ChangedAt          string `json:"chgTimeStr,omitempty"`
}

type feed struct {
	Records []device `json:"records"`
	Error   string   `json:"error,omitempty"`
}

type results struct {
	Camera     feed `json:"camera"`
	Encoder    feed `json:"encoder"`
	Unrecorded feed `json:"unrecorded"`
}

type report struct {
	Sequence   int64     `json:"sequence"`
	CapturedAt time.Time `json:"captured_at"`
	results
}

type counts struct {
	Camera     *int `json:"camera"`
	Encoder    *int `json:"encoder"`
	Unrecorded *int `json:"unrecorded"`
}

type status struct {
	Checked    time.Time `json:"checked"`
	Uploaded   time.Time `json:"uploaded"`
	Counts     counts    `json:"counts"`
	Queued     int       `json:"queued"`
	Collection string    `json:"collection"`
	Connection string    `json:"connection"`
}

type patrolState struct {
	Sequence     int64                      `json:"sequence"`
	BrowserState json.RawMessage            `json:"browser_state"`
	Active       map[string]map[string]bool `json:"active"`
	Status       status                     `json:"status"`
}

func randomToken() (string, error) {
	value := make([]byte, 32)
	if _, err := rand.Read(value); err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(value), nil
}

func portalAddress(address string) (string, error) {
	u, err := url.Parse(strings.TrimSpace(address))
	if err != nil || u.User != nil || u.Fragment != "" || u.Hostname() == "" {
		return "", errors.New("请输入正确的海康平台登录地址。")
	}
	if u.Scheme == "http" {
		ip := net.ParseIP(u.Hostname())
		if ip == nil || ip.To4() == nil || !ip.IsPrivate() {
			return "", errors.New("HTTP 登录仅用于现场私有 IPv4 地址，请检查平台地址。")
		}
	} else if u.Scheme != "https" {
		return "", errors.New("平台地址必须使用 HTTP 或 HTTPS。")
	}
	if u.Path == "" || u.Path == "/" || u.Path == "/portal/" {
		if u.RawQuery != "" {
			return "", errors.New("请输入平台首页或完整登录地址。")
		}
		origin := u.Scheme + "://" + u.Host
		u.Path = "/portal/ui/login"
		u.RawQuery = url.Values{"service": {origin + "/portal/"}}.Encode()
	} else if u.Path != "/portal/ui/login" {
		return "", errors.New("请输入平台登录页地址。")
	}
	if callback := u.Query().Get("service"); callback != "" {
		target, err := url.Parse(callback)
		if err != nil || !sameOrigin(u, target) || target.User != nil {
			return "", errors.New("登录回跳地址必须与海康平台处于同一来源。")
		}
	}
	return u.String(), nil
}

func sameOrigin(a, b *url.URL) bool {
	port := func(u *url.URL) string {
		if p := u.Port(); p != "" {
			return p
		}
		if u.Scheme == "https" {
			return "443"
		}
		return "80"
	}
	return a.Scheme == b.Scheme && strings.EqualFold(a.Hostname(), b.Hostname()) && port(a) == port(b)
}

func normalizeFeed(f feed, unrecorded bool) feed {
	if f.Error != "" && f.Records == nil {
		return f
	}
	if f.Records == nil || f.Error != "" || len(f.Records) > 50_000 {
		return feed{Error: "未取得完整巡检结果。"}
	}
	seen := make(map[string]bool, len(f.Records))
	for _, row := range f.Records {
		if strings.TrimSpace(row.Code) == "" || seen[row.Code] || (unrecorded && (row.Online != "1" || row.Recording != "0")) {
			return feed{Error: "巡检结果中存在缺少编码、重复或状态不符的记录。"}
		}
		seen[row.Code] = true
	}
	return f
}

func normalize(r results) results {
	return results{normalizeFeed(r.Camera, false), normalizeFeed(r.Encoder, false), normalizeFeed(r.Unrecorded, true)}
}

func failAll(message string) results {
	f := feed{Error: message}
	return results{f, f, f}
}

func observe(state *patrolState, r results) (counts, int) {
	if state.Active == nil {
		state.Active = make(map[string]map[string]bool)
	}
	var c counts
	newOffline := 0
	for _, item := range []struct {
		kind string
		feed feed
		out  **int
	}{{"camera", r.Camera, &c.Camera}, {"encoder", r.Encoder, &c.Encoder}} {
		if item.feed.Error != "" {
			continue
		}
		active := state.Active[item.kind]
		if active == nil {
			active = make(map[string]bool)
			state.Active[item.kind] = active
		}
		offline := 0
		for _, d := range item.feed.Records {
			switch d.Online {
			case "0":
				offline++
				if !active[d.Code] {
					active[d.Code] = true
					newOffline++
				}
			case "1":
				delete(active, d.Code)
			}
		}
		*item.out = &offline
	}
	if r.Unrecorded.Error == "" {
		n := len(r.Unrecorded.Records)
		c.Unrecorded = &n
	}
	return c, newOffline
}

func countText(value *int) string {
	if value == nil {
		return "待更新"
	}
	return fmt.Sprintf("%d 个", *value)
}

func countLines(c counts) string {
	return "视频监控点离线 " + countText(c.Camera) +
		"\r\n录像机设备离线 " + countText(c.Encoder) +
		"\r\n未录制监控点 " + countText(c.Unrecorded)
}

func collectionText(r results) string {
	for _, f := range []feed{r.Camera, r.Encoder, r.Unrecorded} {
		if f.Error != "" {
			return "部分或全部查询未完成。" + f.Error
		}
	}
	return "三项巡检成功。"
}

type workbenchClient struct {
	base string
	http *http.Client
}

func newClient(base string) workbenchClient {
	return workbenchClient{
		base: base,
		http: &http.Client{
			Timeout:       13 * time.Second,
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		},
	}
}

func (c workbenchClient) post(ctx context.Context, endpoint, token string, payload any) error {
	data, err := json.Marshal(payload)
	if err != nil {
		return errors.New("巡检数据编码失败。")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, c.base+collectorAPI+endpoint, bytes.NewReader(data))
	if err != nil {
		return errors.New("工作台请求无法建立。")
	}
	req.Header.Set("Content-Type", "application/json")
	if token != "" {
		req.Header.Set("X-Hikvision-Collector", token)
	}
	response, err := c.http.Do(req)
	if err != nil {
		return errors.New("无法连接聚成工作台，巡检结果留待重试上传。")
	}
	defer response.Body.Close()
	if response.StatusCode == http.StatusForbidden || response.StatusCode == http.StatusUnauthorized {
		return errUnauthorized
	}
	if response.StatusCode != http.StatusOK {
		if response.StatusCode == http.StatusBadRequest {
			return errors.New("工作台拒绝巡检数据，请检查系统时间或更新巡检程序。")
		}
		return fmt.Errorf("工作台暂时无法处理巡检数据（HTTP %d）。", response.StatusCode)
	}
	var body struct {
		Code *int `json:"code"`
		Data struct {
			Paired   bool `json:"paired"`
			Accepted bool `json:"accepted"`
		} `json:"data"`
	}
	if json.NewDecoder(io.LimitReader(response.Body, 64*1024)).Decode(&body) != nil || body.Code == nil || *body.Code != 0 ||
		(endpoint == "/enroll" && !body.Data.Paired) || (endpoint == "/upload" && !body.Data.Accepted) {
		return errors.New("工作台未确认本次请求，请等待重试。")
	}
	return nil
}

func (c workbenchClient) enroll(ctx context.Context, cfg configuration, computer string) error {
	return c.post(ctx, "/enroll", "", map[string]string{
		"pairing_code": cfg.PairingCode, "token": cfg.Token,
		"installation_id": cfg.InstallationID, "computer": computer,
	})
}

func (c workbenchClient) upload(ctx context.Context, cfg configuration, payload report) error {
	return c.post(ctx, "/upload", cfg.Token, payload)
}
