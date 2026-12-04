package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"regexp"
	"strconv"
	"strings"
)

// jsonField follows a dotted path of object keys and array indexes.
func jsonField(v any, path string) (any, error) {
	for k := range strings.SplitSeq(path, ".") {
		switch x := v.(type) {
		case map[string]any:
			var ok bool
			v, ok = x[k]
			if !ok {
				return nil, errors.New("field missing")
			}
		case []any:
			i, e := strconv.Atoi(k)
			if e != nil || i < 0 || i >= len(x) {
				return nil, errors.New("index missing")
			}
			v = x[i]
		default:
			return nil, errors.New("field missing")
		}
	}
	return v, nil
}

// fieldText is what json-get prints for a value, as a shell command
// substitution would capture it: strings as they are, anything else as JSON.
func fieldText(v any) (string, error) {
	if s, ok := v.(string); ok {
		return strings.TrimRight(s, "\n"), nil
	}
	var b bytes.Buffer
	if e := json.NewEncoder(&b).Encode(v); e != nil {
		return "", e
	}
	return strings.TrimRight(b.String(), "\n"), nil
}

// Names are limited to lowercase shell identifiers, so an assignment can never
// replace PATH, IFS or another variable the scripts rely on.
var shellVarName = regexp.MustCompile(`^[a-z][a-z0-9_]{0,31}$`)

func shellQuote(s string) string {
	return "'" + strings.ReplaceAll(strings.ReplaceAll(s, "\x00", ""), "'", `'\''`) + "'"
}

// jsonVars reads several fields in one call and returns shell assignments for
// eval. "@FILE" selects the document for the NAME=FIELD arguments after it. A
// file that cannot be read or parsed, and a missing field, yield no
// assignment, so the caller's preset value stays: the same outcome as a
// failing json-get with a fallback.
func jsonVars(args []string) (string, error) {
	var out strings.Builder
	var doc any
	selected, readable := false, false
	for _, a := range args {
		if path, ok := strings.CutPrefix(a, "@"); ok {
			selected, readable, doc = true, false, nil
			if b, e := os.ReadFile(path); e == nil && json.Unmarshal(b, &doc) == nil {
				readable = true
			}
			continue
		}
		name, field, ok := strings.Cut(a, "=")
		if !ok || !selected || field == "" || !shellVarName.MatchString(name) {
			return "", errors.New("json-vars @FILE NAME=FIELD...")
		}
		if !readable {
			continue
		}
		v, e := jsonField(doc, field)
		if e != nil {
			continue
		}
		text, e := fieldText(v)
		if e != nil {
			return "", e
		}
		out.WriteString(name)
		out.WriteByte('=')
		out.WriteString(shellQuote(text))
		out.WriteByte('\n')
	}
	return out.String(), nil
}
