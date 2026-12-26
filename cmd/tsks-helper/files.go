package main

import (
	"bufio"
	"errors"
	"io"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

func temporaryFile(template string) (string, error) {
	if !strings.HasSuffix(template, "XXXXXX") {
		return "", errors.New("temporary file template must end with XXXXXX")
	}
	pattern := strings.TrimSuffix(filepath.Base(template), "XXXXXX") + "*"
	f, e := os.CreateTemp(filepath.Dir(template), pattern)
	if e != nil {
		return "", e
	}
	if e = f.Close(); e != nil {
		os.Remove(f.Name())
		return "", e
	}
	return f.Name(), nil
}

func atomicLink(target, path string) error {
	if filepath.IsAbs(target) || strings.Contains(target, "..") || !strings.HasPrefix(target, "cores/") {
		return errors.New("invalid core link target")
	}
	if fi, e := os.Lstat(path); e == nil && fi.Mode()&os.ModeSymlink == 0 {
		return errors.New("core pointer is not a symlink")
	}
	resolved := filepath.Join(filepath.Dir(path), target)
	fi, e := os.Stat(resolved)
	if e != nil || !fi.IsDir() {
		return errors.New("core target does not exist")
	}
	f, e := os.CreateTemp(filepath.Dir(path), ".core-link-*")
	if e != nil {
		return e
	}
	name := f.Name()
	f.Close()
	os.Remove(name)
	defer os.Remove(name)
	if e = os.Symlink(target, name); e != nil {
		return e
	}
	if e = os.Rename(name, path); e != nil {
		return e
	}
	dir, e := os.Open(filepath.Dir(path))
	if e != nil {
		return e
	}
	defer dir.Close()
	return dir.Sync()
}

// openLog opens a log for appending. Task logs live in a directory other
// programs may write to: a link put in a log's place is not followed, and
// a FIFO there neither blocks the writer nor receives the log.
func openLog(path string) (*os.File, error) {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_APPEND|os.O_CREATE|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0600)
	if err != nil {
		return nil, err
	}
	if st, err := f.Stat(); err != nil || !st.Mode().IsRegular() {
		f.Close()
		return nil, errors.New("log is not a regular file")
	}
	return f, nil
}

func logStream(input io.Reader, path string, limit int64) error {
	reader := bufio.NewReaderSize(input, 65536)
	var line []byte
	oversized := false
	for {
		part, e := reader.ReadSlice('\n')
		if len(line)+len(part) <= 65536 && !oversized {
			line = append(line, part...)
		} else {
			oversized = true
			line = nil
		}
		if errors.Is(e, bufio.ErrBufferFull) {
			continue
		}
		if len(line) > 0 || oversized {
			// Redaction can make a line longer, so its result counts as well.
			clean := []byte(redact(string(line)))
			if oversized || len(clean) > 65536 {
				clean = []byte("[oversized log entry omitted]\n")
			}
			if st, se := os.Stat(path); se == nil && st.Size()+int64(len(clean)) > limit {
				_ = os.Remove(path + ".1")
				if se = os.Rename(path, path+".1"); se != nil {
					return se
				}
			}
			f, se := openLog(path)
			if se != nil {
				return se
			}
			_, se = f.Write(clean)
			f.Close()
			if se != nil {
				return se
			}
		}
		line = nil
		oversized = false
		if e != nil {
			if errors.Is(e, io.EOF) {
				return nil
			}
			return e
		}
	}
}
