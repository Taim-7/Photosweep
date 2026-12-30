// SPDX-License-Identifier: GPL-3.0-only
// PhotoSweep Windows launcher. No system installation, model download or privilege elevation. Local text assets bundled.
package main

import (
	"archive/zip"
	"bytes"
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

//go:embed payload.zip
var payload []byte

//go:embed downloads.json
var pinned []byte

type asset struct {
	Name, URL, SHA256 string
	Size              int64
}

func hash(b []byte) string { s := sha256.Sum256(b); return hex.EncodeToString(s[:]) }
func valid(p string) bool {
	if p == "" || strings.HasPrefix(p, "/") || strings.ContainsAny(p, ":\\\x00") {
		return false
	}
	for _, v := range strings.Split(p, "/") {
		if v == "" || v == "." || v == ".." || strings.TrimRight(v, ". ") != v {
			return false
		}
		r := strings.ToLower(strings.Split(v, ".")[0])
		if r == "con" || r == "nul" || r == "aux" || r == "prn" || r == "conin$" || r == "conout$" || (len(r) == 4 && (strings.HasPrefix(r, "lpt") || strings.HasPrefix(r, "com")) && r[3] >= '0' && r[3] <= '9') {
			return false
		}
	}
	return true
}
func unzip(z *zip.Reader, dest string) error {
	seen := map[string]bool{}
	var total uint64
	for _, f := range z.File {
		n := strings.TrimSuffix(f.Name, "/")
		if !valid(n) || f.Mode()&os.ModeSymlink != 0 || seen[strings.ToLower(n)] {
			return fmt.Errorf("invalid archive entry: %s", n)
		}
		seen[strings.ToLower(n)] = true
		if f.UncompressedSize64 > 500<<20 || total+f.UncompressedSize64 > 700<<20 {
			return errors.New("archive exceeds expected size")
		}
		total += f.UncompressedSize64
		p := filepath.Join(dest, filepath.FromSlash(n))
		if f.FileInfo().IsDir() {
			if e := os.MkdirAll(p, 0700); e != nil {
				return e
			}
			continue
		}
		if e := os.MkdirAll(filepath.Dir(p), 0700); e != nil {
			return e
		}
		in, e := f.Open()
		if e != nil {
			return e
		}
		out, e := os.OpenFile(p, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
		if e != nil {
			in.Close()
			return e
		}
		copied, ce := io.Copy(out, io.LimitReader(in, int64(f.UncompressedSize64)+1))
		ic := in.Close()
		oc := out.Close()
		if ce != nil {
			return ce
		}
		if ic != nil {
			return ic
		}
		if oc != nil {
			return oc
		}
		if copied != int64(f.UncompressedSize64) {
			return errors.New("archive length mismatch")
		}
	}
	return nil
}
func assets() ([]asset, error) {
	var a []asset
	if e := json.Unmarshal(pinned, &a); e != nil {
		return nil, e
	}
	if len(a) != 10 {
		return nil, errors.New("unexpected download manifest")
	}
	for _, t := range a {
		u, e := url.Parse(t.URL)
		if e != nil || u.Scheme != "https" || u.User != nil || u.RawQuery != "" || !(u.Host == "www.python.org" || u.Host == "files.pythonhosted.org") || !valid(t.Name) || filepath.Base(t.Name) != t.Name || len(t.SHA256) != 64 || t.Size <= 0 || t.Size > 100<<20 {
			return nil, errors.New("invalid pinned file")
		}
	}
	return a, nil
}

var client = &http.Client{Timeout: 10 * time.Minute, CheckRedirect: func(_ *http.Request, _ []*http.Request) error {
	return errors.New("redirect refused for a pinned download")
}}

func verified(name string, t asset) bool {
	f, e := os.Open(name)
	if e != nil {
		return false
	}
	defer f.Close()
	st, e := f.Stat()
	if e != nil || !st.Mode().IsRegular() || st.Size() != t.Size {
		return false
	}
	h := sha256.New()
	_, e = io.Copy(h, f)
	return e == nil && hex.EncodeToString(h.Sum(nil)) == t.SHA256
}
func get(dir string, t asset) error {
	dest := filepath.Join(dir, t.Name)
	if verified(dest, t) {
		return nil
	}
	res, e := client.Get(t.URL)
	if e != nil {
		return e
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return fmt.Errorf("%s: %s", t.Name, res.Status)
	}
	if res.ContentLength >= 0 && res.ContentLength != t.Size {
		return fmt.Errorf("%s: incorrect download size", t.Name)
	}
	tmp, e := os.CreateTemp(dir, "part-*")
	if e != nil {
		return e
	}
	part := tmp.Name()
	defer os.Remove(part)
	h := sha256.New()
	n, ce := io.Copy(io.MultiWriter(tmp, h), io.LimitReader(res.Body, t.Size+1))
	cl := tmp.Close()
	if ce != nil {
		return ce
	}
	if cl != nil {
		return cl
	}
	if n != t.Size || hex.EncodeToString(h.Sum(nil)) != t.SHA256 {
		return fmt.Errorf("%s: verification failed; nothing was installed", t.Name)
	}
	if e = os.Rename(part, dest); e != nil && !verified(dest, t) {
		return e
	}
	return nil
}
func hasFile(f string) bool {
	st, e := os.Lstat(f)
	return e == nil && st.Mode().IsRegular() && st.Size() > 0
}
func ready(r, id string) bool {
	b, e := os.ReadFile(filepath.Join(r, "READY"))
	return e == nil && string(b) == id && hasFile(filepath.Join(r, "runtime", "pythonw.exe")) && hasFile(filepath.Join(r, "runtime", "python.exe")) && hasFile(filepath.Join(r, "windows_entry.py")) && hasFile(filepath.Join(r, "source", "app", "run.py")) && hasFile(filepath.Join(r, "runtime", "Lib", "site-packages", "PySide6", "QtWidgets.pyd"))
}
func execAt(dir, exe string, args ...string) error {
	c := exec.Command(exe, args...)
	c.Dir = dir
	c.Stdin = nil
	c.Stdout = os.Stdout
	c.Stderr = os.Stderr
	return c.Run()
}
func prepareOCR(st, rt, py, pip, pipWheel string, execute func(string, string, ...string) error) error {
	// The optional OCR wheels are embedded with their original licences and
	// installed only to an isolated subdirectory, never from the network.
	// A missing Microsoft runtime or failed optional install must not stop
	// normal matching, quick sorting, review or undo.
	ocr := filepath.Join(rt, "ocr-packages")
	ocrWheels := filepath.Join(st, "source", "packaging", "windows-launcher", "ocr-wheels")
	fmt.Println("Preparing optional offline text recognition.")
	ocrError := execute(st, py, "-I", "-B", "-c", pip, pipWheel, "--isolated", "--disable-pip-version-check", "--no-input", "install", "--no-index", "--no-cache-dir", "--no-compile", "--no-deps", "--only-binary=:all:", "--require-hashes", "--find-links", ocrWheels, "--target", ocr, "-r", filepath.Join(ocrWheels, "requirements.txt"))
	if ocrError == nil {
		ocrError = execute(st, py, "-I", "-B", "-c", "import onnxruntime; assert 'CPUExecutionProvider' in onnxruntime.get_available_providers()")
	}
	if ocrError != nil {
		// Only a newly-created optional private staging subfolder is removed.
		_ = os.RemoveAll(ocr)
	}
	return ocrError
}
func install(base, id string) (string, error) { return installWith(base, id, get, execAt) }
func installWith(base, id string, fetch func(string, asset) error, execute func(string, string, ...string) error) (string, error) {
	var dest string
	for suffix := 0; suffix < 32; suffix++ {
		name := "1.18.24-" + id[:12]
		if suffix > 0 {
			name += fmt.Sprintf("-repair%d", suffix)
		}
		dest = filepath.Join(base, name)
		if ready(dest, id) {
			return dest, nil
		}
		_, e := os.Lstat(dest)
		if os.IsNotExist(e) {
			break
		}
		if e != nil {
			return "", e
		}
		if suffix == 31 {
			return "", errors.New("several incomplete installations were found; see the program directory: " + base)
		}
	}

	if e := os.MkdirAll(base, 0700); e != nil {
		return "", e
	}
	a, e := assets()
	if e != nil {
		return "", e
	}
	st, e := os.MkdirTemp(base, "preparing-")
	if e != nil {
		return "", e
	}
	defer os.RemoveAll(st)
	cache := filepath.Join(base, "downloads")
	if e = os.MkdirAll(cache, 0700); e != nil {
		return "", e
	}
	fmt.Println("Setting up PhotoSweep for this user. First open downloads about 150 MB from Python.org and PyPI. Allow about 1.8 GB of free space. Your existing PhotoSweep and photos stay untouched.")
	for i, t := range a {
		fmt.Printf("[%d/%d] %s\n", i+1, len(a), t.Name)
		if e = fetch(cache, t); e != nil {
			return "", e
		}
	}
	z, e := zip.NewReader(bytes.NewReader(payload), int64(len(payload)))
	if e != nil {
		return "", e
	}
	if e = unzip(z, st); e != nil {
		return "", e
	}
	rt := filepath.Join(st, "runtime")
	rz, e := zip.OpenReader(filepath.Join(cache, a[0].Name))
	if e != nil {
		return "", e
	}
	e = unzip(&rz.Reader, rt)
	rz.Close()
	if e != nil {
		return "", e
	}
	if !hasFile(filepath.Join(rt, "python312._pth")) {
		return "", errors.New("runtime didn't contain its expected isolation file")
	}
	if e = os.WriteFile(filepath.Join(rt, "python312._pth"), []byte("python312.zip\r\n.\r\n..\r\nLib/site-packages\r\nocr-packages\r\nimport site\r\n"), 0600); e != nil {
		return "", e
	}
	// Pin both package bytes and the local install operation. pip is never fetched at run time from a configurable index.
	pip := "import runpy,sys;sys.path.insert(0,sys.argv.pop(1));sys.argv[0]='pip';runpy.run_module('pip',run_name='__main__')"
	py := filepath.Join(rt, "python.exe")
	if e = execute(st, py, "-I", "-B", "-c", pip, filepath.Join(cache, a[len(a)-1].Name), "--isolated", "--disable-pip-version-check", "--no-input", "install", "--no-index", "--no-cache-dir", "--no-compile", "--no-deps", "--only-binary=:all:", "--require-hashes", "--find-links", cache, "--target", filepath.Join(rt, "Lib", "site-packages"), "-r", filepath.Join(st, "requirements-win64.txt")); e != nil {
		return "", fmt.Errorf("could not prepare the verified Windows components: %w", e)
	}
	if e = execute(st, py, "-I", "-B", "-c", "import PySide6.QtWidgets,numpy,scipy,PIL,pillow_heif,send2trash,mutagen"); e != nil {
		return "", fmt.Errorf("Windows component check failed: %w", e)
	}
	if prepareOCR(st, rt, py, pip, filepath.Join(cache, a[len(a)-1].Name), execute) != nil {
		// The base app was already verified and remains usable.
		fmt.Println("Text recognition was not prepared. Normal PhotoSweep functions are available.")
	}
	if e = os.WriteFile(filepath.Join(st, "READY"), []byte(id), 0600); e != nil {
		return "", e
	}
	if e = os.Rename(st, dest); e != nil && !ready(dest, id) {
		return "", e
	}
	return dest, nil
}
func run() error {
	if runtime.GOOS != "windows" {
		return errors.New("PhotoSweep needs 64-bit Windows")
	}
	smoke := len(os.Args) == 2 && os.Args[1] == "--smoke-test"
	if len(os.Args) > 1 && !smoke {
		return errors.New("open PhotoSweep.exe directly")
	}
	local, e := os.UserCacheDir()
	if e != nil || !filepath.IsAbs(local) {
		return errors.New("could not locate Local AppData")
	}
	id := hash(append(append([]byte("PhotoSweep-bundle-20261221-v1"), payload...), pinned...))
	dest, e := install(filepath.Join(local, "PhotoSweep-Windows-Setup"), id)
	if e != nil {
		return e
	}
	if smoke {
		return execAt(dest, filepath.Join(dest, "runtime", "python.exe"), "-E", "-B", filepath.Join(dest, "windows_entry.py"), "--smoke-test")
	}
	cmd := exec.Command(filepath.Join(dest, "runtime", "pythonw.exe"), "-E", "-B", filepath.Join(dest, "windows_entry.py"))
	cmd.Dir = dest
	if e = cmd.Start(); e != nil {
		return e
	}
	return cmd.Process.Release()
}
func main() {
	if e := run(); e != nil {
		fmt.Fprintln(os.Stderr, "PhotoSweep could not open:", e)
		fmt.Fprintln(os.Stderr, "Your photos and previous installation weren't changed. Check your connection and free space, then reopen PhotoSweep.exe.")
		if len(os.Args) == 1 {
			fmt.Print("Press Enter to close.")
			fmt.Scanln()
		}
		os.Exit(1)
	}
}
