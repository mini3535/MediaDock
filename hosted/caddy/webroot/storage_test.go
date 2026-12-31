package webroot

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/caddyserver/certmagic"
)

const domain = "media.example.test"
const key = "acme/local-ca/challenge_tokens/" + domain + ".json"
const token = "Az_hP-0123456789012345678901234"

func fixture(t *testing.T) (*publicChallenge, string) {
	t.Helper()
	dir := t.TempDir()
	raw, err := (Storage{Domain: domain, Directory: dir}).CertMagicStorage()
	if err != nil {
		t.Fatal(err)
	}
	s := raw.(*publicChallenge)
	s.FileStorage = &certmagic.FileStorage{Path: t.TempDir()}
	return s, dir
}

func challenge(t *testing.T, name, host string) []byte {
	t.Helper()
	body, err := json.Marshal(map[string]any{
		"type": "http-01", "token": name, "keyAuthorization": name + "." + strings.Repeat("a", 43),
		"identifier": map[string]string{"type": "dns", "value": host},
	})
	if err != nil {
		t.Fatal(err)
	}
	return body
}

func TestIssuanceAndRenewal(t *testing.T) {
	s, dir := fixture(t)
	ctx := context.Background()
	for _, name := range []string{token, token + "new"} {
		value := challenge(t, name, domain)
		if err := s.Store(ctx, key, value); err != nil {
			t.Fatal(err)
		}
		if got, err := s.Load(ctx, key); err != nil || string(got) != string(value) {
			t.Fatal("private challenge is missing")
		}
		response := filepath.Join(dir, name)
		data, err := os.ReadFile(response)
		if err != nil || string(data) != name+"."+strings.Repeat("a", 43) {
			t.Fatal("unexpected public response")
		}
		if info, err := os.Stat(response); err != nil || info.Mode().Perm() != 0644 {
			t.Fatal("existing webserver cannot read response")
		}
		if err := s.Delete(ctx, key); err != nil {
			t.Fatal(err)
		}
		if files, err := os.ReadDir(dir); err != nil || len(files) != 0 || s.Exists(ctx, key) {
			t.Fatal("challenge was not cleaned up")
		}
	}
}

func TestPrivateDataAndUnrelatedChallengesStayPrivate(t *testing.T) {
	s, dir := fixture(t)
	ctx := context.Background()
	for _, k := range []string{"certificates/ca/host/host.key", "acme/local-ca/users/example.key", "acme/local-ca/challenge_tokens/other.test.json"} {
		if err := s.Store(ctx, k, []byte("private data")); err != nil {
			t.Fatal(err)
		}
		if !s.Exists(ctx, k) {
			t.Fatal("missing private data")
		}
	}
	for _, value := range [][]byte{challenge(t, "../"+token, domain), challenge(t, token, "other.example.test"), []byte("broken"), []byte(strings.Replace(string(challenge(t, token, domain)), ".aaa", ".a/b", 1))} {
		if err := s.Store(ctx, key, value); err == nil {
			t.Fatal("invalid challenge accepted")
		}
	}
	if files, err := os.ReadDir(dir); err != nil || len(files) != 0 {
		t.Fatal("published private data")
	}
}

func TestWebsiteFilesNeverOverwrittenOrRemoved(t *testing.T) {
	s, dir := fixture(t)
	ctx := context.Background()
	path := filepath.Join(dir, token)
	existing := []byte("already exists")
	if err := os.WriteFile(path, existing, 0644); err != nil {
		t.Fatal(err)
	}
	if err := s.Store(ctx, key, challenge(t, token, domain)); err == nil {
		t.Fatal("overwrote existing response")
	}
	if data, err := os.ReadFile(path); err != nil || string(data) != string(existing) {
		t.Fatal("overwrote website file")
	}
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	if err := s.Store(ctx, key, challenge(t, token, domain)); err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(path); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, existing, 0644); err != nil {
		t.Fatal(err)
	}
	if err := s.Delete(ctx, key); err != nil {
		t.Fatal(err)
	}
	if data, err := os.ReadFile(path); err != nil || string(data) != string(existing) {
		t.Fatal("removed another website file")
	}
}

func TestFailedPrivateWriteRemovesResponse(t *testing.T) {
	s, dir := fixture(t)
	if err := os.WriteFile(filepath.Join(s.Path, "acme"), nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := s.Store(context.Background(), key, challenge(t, token, domain)); err == nil {
		t.Fatal("expected failure")
	}
	if files, err := os.ReadDir(dir); err != nil || len(files) != 0 {
		t.Fatal("orphaned challenge")
	}
}
