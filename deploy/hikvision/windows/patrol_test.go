package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestOfflineDedupAndRecovery(t *testing.T) {
	state := patrolState{}
	first := results{
		Camera:     feed{Records: []device{{Code: "c", Online: "0"}}},
		Encoder:    feed{Records: []device{{Code: "e", Online: "0"}}},
		Unrecorded: feed{Records: []device{{Code: "other", Online: "1", Recording: "0"}}},
	}
	count, n := observe(&state, normalize(first))
	if n != 2 || *count.Camera != 1 || *count.Encoder != 1 || *count.Unrecorded != 1 {
		t.Fatal("first scan must include all three criteria")
	}
	if _, n := observe(&state, normalize(first)); n != 0 {
		t.Fatal("persistent outages must not repeat the popup")
	}
	observe(&state, results{Camera: feed{Error: "network"}, Encoder: feed{Records: []device{{Code: "e", Online: "-1"}}}})
	if _, n := observe(&state, normalize(first)); n != 0 {
		t.Fatal("errors and unknown states must not resolve an outage")
	}
	observe(&state, results{Camera: feed{Records: []device{{Code: "c", Online: "1"}}}, Encoder: feed{Error: "offline"}})
	if _, n := observe(&state, normalize(first)); n != 1 {
		t.Fatal("an offline event after recovery must alert again")
	}
}

func TestPortalURLAndFeedValidation(t *testing.T) {
	url, err := portalAddress("http://10.0.0.5/")
	if err != nil || !strings.Contains(url, "/portal/ui/login?") {
		t.Fatalf("private portal: %v", err)
	}
	for _, input := range []string{
		"http://example.org/", "http://10.0.0.5/portal/ui/login?service=http://10.0.0.6/",
		"https://user:pass@example.org/portal/ui/login", "file:///tmp/x",
	} {
		if _, err := portalAddress(input); err == nil {
			t.Fatalf("accepted invalid portal %s", input)
		}
	}
	bad := feed{Records: []device{{Code: "x", Online: "0", Recording: "0"}}}
	if normalizeFeed(bad, true).Error == "" {
		t.Fatal("a point must be online and unrecorded")
	}
	duplicated := feed{Records: []device{{Code: "c"}, {Code: "c"}}}
	if normalizeFeed(duplicated, false).Error == "" {
		t.Fatal("duplicates must fail the entire feed")
	}
}

func TestNormalizeTokenRemovesClipboardWhitespace(t *testing.T) {
	token, _ := randomToken()
	if normalizeToken(" \u200b"+token[:14]+"\n"+token[14:]+"\ufeff ") != token {
		t.Fatal("clipboard whitespace should be ignored")
	}
}

func TestWorkbenchProtocol(t *testing.T) {
	token, _ := randomToken()
	id, _ := randomToken()
	code, _ := randomToken()
	cfg := configuration{Token: token, InstallationID: id, PairingCode: code}
	hits := 0
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits++
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case collectorAPI + "/enroll":
			var body map[string]string
			if json.NewDecoder(r.Body).Decode(&body) != nil || body["token"] != token || body["pairing_code"] != code {
				t.Error("invalid enrollment request")
			}
			w.Write([]byte(`{"code":0,"data":{"paired":true}}`))
		case collectorAPI + "/upload":
			if r.Header.Get("X-Hikvision-Collector") != token {
				t.Error("missing scoped token")
			}
			var body map[string]any
			if json.NewDecoder(r.Body).Decode(&body) != nil || body["sequence"].(float64) != 1 || body["camera"] == nil {
				t.Error("invalid patrol request")
			}
			w.Write([]byte(`{"code":0,"data":{"accepted":true,"duplicate":false}}`))
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()
	client := newClient(server.URL)
	if err := client.enroll(context.Background(), cfg, "fixture"); err != nil {
		t.Fatal(err)
	}
	r := report{Sequence: 1, CapturedAt: time.Now(), results: results{
		Camera: feed{Records: []device{}}, Encoder: feed{Error: "test"}, Unrecorded: feed{Records: []device{}},
	}}
	if err := client.upload(context.Background(), cfg, r); err != nil {
		t.Fatal(err)
	}
	if hits != 2 {
		t.Fatal("wrong request count")
	}
}
