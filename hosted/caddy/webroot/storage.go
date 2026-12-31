// Package webroot publishes just the public HTTP-01 response to a directory
// already served by a different web server. Caddy keeps its normal private
// file storage, ACME account, certificate manager and renewal schedule.
package webroot

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"

	"github.com/caddyserver/caddy/v2"
	"github.com/caddyserver/caddy/v2/caddyconfig/caddyfile"
	"github.com/caddyserver/certmagic"
	"github.com/mholt/acmez/v3/acme"
)

func init() { caddy.RegisterModule(Storage{}) }

// Storage exposes no configurable path to private storage. The public directory
// is a separate mount, restricted to .well-known/acme-challenge by Compose.
type Storage struct {
	Domain    string `json:"domain"`
	Directory string `json:"directory"`
}

func (Storage) CaddyModule() caddy.ModuleInfo {
	return caddy.ModuleInfo{ID: "caddy.storage.mediadock_webroot", New: func() caddy.Module { return new(Storage) }}
}

func (s *Storage) UnmarshalCaddyfile(d *caddyfile.Dispenser) error {
	if !d.Next() || !d.AllArgs(&s.Domain, &s.Directory) {
		return d.ArgErr()
	}
	return nil
}

func (s Storage) CertMagicStorage() (certmagic.Storage, error) {
	info, err := os.Lstat(s.Directory)
	if err != nil || !info.IsDir() || !filepath.IsAbs(s.Directory) || s.Domain == "" || certmagic.StorageKeys.Safe(s.Domain) != s.Domain {
		return nil, errors.New("invalid MediaDock HTTP-01 directory or domain")
	}
	// Validate writes under the container UID before any ACME order is started.
	probe, err := os.CreateTemp(s.Directory, ".mediadock-check-")
	if err != nil {
		return nil, fmt.Errorf("验证目录不可写，请检查网站目录权限或改用其他验证方式: %w", err)
	}
	if err := errors.Join(probe.Close(), os.Remove(probe.Name())); err != nil {
		return nil, err
	}
	return &publicChallenge{FileStorage: caddy.DefaultStorage, settings: s, files: make(map[string]*os.File)}, nil
}

type publicChallenge struct {
	*certmagic.FileStorage
	settings Storage
	mu       sync.Mutex
	files    map[string]*os.File
}

var tokenPattern = regexp.MustCompile("^[A-Za-z0-9_-]{20,256}$")

// CertMagic's distributed HTTP-01 solver stores the challenge synchronously
// before asking the CA to validate, including on unattended renewal. Match
// only that exact key layout and a valid public response for this hostname.
func (s *publicChallenge) Store(ctx context.Context, key string, value []byte) error {
	parts := strings.Split(key, "/")
	if len(parts) != 4 || parts[0] != "acme" || parts[2] != "challenge_tokens" || parts[3] != s.settings.Domain+".json" {
		return s.FileStorage.Store(ctx, key, value)
	}
	var challenge acme.Challenge
	if err := json.Unmarshal(value, &challenge); err != nil {
		return errors.New("invalid HTTP-01 challenge")
	}
	if challenge.Type != acme.ChallengeTypeHTTP01 {
		return s.FileStorage.Store(ctx, key, value)
	}
	token, fingerprint, ok := strings.Cut(challenge.KeyAuthorization, ".")
	if !ok || challenge.Identifier.Type != "dns" || challenge.Identifier.Value != s.settings.Domain || token != challenge.Token || !tokenPattern.MatchString(token) || len(fingerprint) != 43 || !tokenPattern.MatchString(fingerprint) {
		return errors.New("unexpected HTTP-01 response")
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if _, exists := s.files[key]; exists {
		return errors.New("HTTP-01 challenge already active")
	}
	name := filepath.Join(s.settings.Directory, token)
	f, err := os.OpenFile(name, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0644)
	if err != nil {
		return fmt.Errorf("creating HTTP-01 response: %w", err)
	}
	_, err = f.WriteString(challenge.KeyAuthorization)
	if err == nil {
		err = f.Chmod(0644)
	}
	if err == nil {
		err = s.FileStorage.Store(ctx, key, value)
	}
	if err != nil {
		_ = s.remove(f)
		return err
	}
	// Keep the descriptor until cleanup so its inode cannot be recycled.
	s.files[key] = f
	return nil
}

// Never remove a file which belonged to the existing website or was replaced.
func (s *publicChallenge) remove(f *os.File) error {
	defer f.Close()
	created, err := f.Stat()
	if err != nil {
		return err
	}
	name := f.Name()
	current, err := os.Lstat(name)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	if !os.SameFile(current, created) {
		return nil
	}
	return os.Remove(name)
}

func (s *publicChallenge) Delete(ctx context.Context, key string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	var err error
	if file, ok := s.files[key]; ok {
		err = s.remove(file)
		delete(s.files, key)
	}
	return errors.Join(err, s.FileStorage.Delete(ctx, key))
}

var _ caddy.StorageConverter = (*Storage)(nil)
var _ caddyfile.Unmarshaler = (*Storage)(nil)
