package main

import (
	"archive/zip"
	"bytes"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

type transport func(*http.Request) (*http.Response, error)

func (t transport) RoundTrip(q *http.Request) (*http.Response, error) { return t(q) }
func TestCorruptDownloadRetry(t *testing.T) {
	d := t.TempDir()
	want := []byte("valid")
	a := asset{"x.bin", "https://www.python.org/unit-test", hash(want), int64(len(want))}
	orig := client
	defer func() { client = orig }()
	calls := 0
	client = &http.Client{Transport: transport(func(q *http.Request) (*http.Response, error) {
		calls++
		val := "wrong"
		if calls > 1 {
			val = "valid"
		}
		return &http.Response{StatusCode: 200, ContentLength: 5, Body: io.NopCloser(strings.NewReader(val))}, nil
	})}
	if get(d, a) == nil {
		t.Fatal("accepted bad hash")
	}
	fs, _ := os.ReadDir(d)
	if len(fs) != 0 {
		t.Fatal("incomplete files")
	}
	if e := get(d, a); e != nil {
		t.Fatal(e)
	}
	if e := get(d, a); e != nil || calls != 2 {
		t.Fatal("did not reuse validated cache")
	}
}
func TestPathAndArchives(t *testing.T) {
	for _, n := range []string{"../x", "/x", "a:secret", "a/b.", "a//b", "xyz\\file", "aux", "lpt1.txt", "a/../b", "a/CON "} {
		if valid(n) {
			t.Error(n)
		}
	}
	for _, n := range []string{"app/run.py", "lib/Qt6Core.dll"} {
		if !valid(n) {
			t.Error(n)
		}
	}
	var b bytes.Buffer
	w := zip.NewWriter(&b)
	f, _ := w.Create("X")
	f.Write([]byte("x"))
	f, _ = w.Create("x")
	f.Write([]byte("y"))
	w.Close()
	z, _ := zip.NewReader(bytes.NewReader(b.Bytes()), int64(b.Len()))
	if unzip(z, t.TempDir()) == nil {
		t.Fatal("accepted duplicate Win path")
	}
}
func TestInstallFromSpacedDirectory(t *testing.T) {
	base := filepath.Join(t.TempDir(), "my portable folder with spaces", "PhotoSweep-Windows-Setup")
	id := hash(payload)
	a, e := assets()
	if e != nil {
		t.Fatal(e)
	}
	fetches, installs := 0, 0
	fail := true
	fetch := func(dir string, a asset) error {
		fetches++
		cacheRoot := os.Getenv("PHOTOSWEEP_TEST_CACHE")
		if cacheRoot == "" {
			t.Skip("set PHOTOSWEEP_TEST_CACHE to exercise exact official archives")
		}
		src := filepath.Join(cacheRoot, a.Name)
		if !verified(src, a) {
			return fmt.Errorf("bad genuine cache %s", src)
		}
		dst := filepath.Join(dir, a.Name)
		if _, e := os.Lstat(dst); os.IsNotExist(e) {
			if e = os.Link(src, dst); e != nil {
				return e
			}
		}
		return nil
	}
	fake := func(dir, exe string, args ...string) error {
		installs++
		if !hasFile(exe) || len(args) < 3 {
			t.Fatal("Windows interpreter absent")
		}
		if installs == 1 && fail {
			return errors.New("simulated interrupted installation")
		}
		if strings.Contains(strings.Join(args, " "), "--require-hashes") {
			for _, opt := range []string{"--no-index", "--only-binary=:all:", "--no-deps", "--require-hashes", "--isolated"} {
				if !strings.Contains(strings.Join(args, " "), opt) {
					t.Error(opt)
				}
			}
			q := filepath.Join(dir, "runtime", "Lib", "site-packages", "PySide6", "QtWidgets.pyd")
			os.MkdirAll(filepath.Dir(q), 0700)
			return os.WriteFile(q, []byte("test native boundary"), 0600)
		}
		return nil
	}
	if _, e := installWith(base, id, fetch, fake); e == nil {
		t.Fatal("partial installation accepted")
	}
	ls, _ := os.ReadDir(base)
	if len(ls) != 1 || ls[0].Name() != "downloads" {
		t.Fatalf("rollback: %v", ls)
	}
	fail = false
	p, e := installWith(base, id, fetch, fake)
	if e != nil || !ready(p, id) {
		t.Fatal(e)
	}
	if installs != 5 || fetches != 2*len(a) {
		t.Fatal(installs, fetches)
	}
	offline := func(string, asset) error { t.Fatal("network on relaunch"); return nil }
	p2, e := installWith(base, id, offline, fake)
	if e != nil || p != p2 {
		t.Fatal(e)
	}
	// Simulate a user preserving an existing partial install; do not remove their files to repair it.
	q := filepath.Join(p, "user-note.txt")
	os.WriteFile(q, []byte("preserved"), 0600)
	os.Remove(filepath.Join(p, "runtime", "pythonw.exe"))
	p3, e := installWith(base, id, fetch, fake)
	if e != nil || p3 == p || !ready(p3, id) {
		t.Fatal(e)
	}
	if b, e := os.ReadFile(q); e != nil || string(b) != "preserved" {
		t.Fatal("old folder overwritten")
	}
}

func TestOptionalTextPreparationFailureDoesNotDamageBase(t *testing.T) {
	root := t.TempDir()
	rt := filepath.Join(root, "runtime")
	_ = os.MkdirAll(rt, 0700)
	base := filepath.Join(rt, "base-file")
	_ = os.WriteFile(base, []byte("preserved"), 0600)
	failed := func(dir, exe string, args ...string) error {
		call := strings.Join(args, " ")
		if !strings.Contains(call, "--no-index") || !strings.Contains(call, "--require-hashes") ||
			!strings.Contains(call, "ocr-packages") || !strings.Contains(call, "ocr-wheels") {
			t.Fatal("optional install not isolated and pinned")
		}
		_ = os.MkdirAll(filepath.Join(rt, "ocr-packages"), 0700)
		return errors.New("optional native runtime not usable")
	}
	if prepareOCR(root, rt, "python.exe", "pip", "pip.whl", failed) == nil {
		t.Fatal("optional error ignored")
	}
	if _, e := os.Stat(filepath.Join(rt, "ocr-packages")); !os.IsNotExist(e) {
		t.Fatal("partial optional package remains")
	}
	if b, e := os.ReadFile(base); e != nil || string(b) != "preserved" {
		t.Fatal("base changed")
	}
}
