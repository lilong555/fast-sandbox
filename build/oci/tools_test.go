package oci_test

import (
	"context"
	"crypto/sha256"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/stretchr/testify/require"
)

func TestNodeDaemonAttestationDoesNotStopStorage(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("node launcher requires Linux flock and process signals")
	}
	for _, mode := range []string{"success", "attestation-retry", "attestation-failure", "socket-timeout", "daemon-exit"} {
		t.Run(mode, func(t *testing.T) {
			dir := t.TempDir()
			socketDir, tools := filepath.Join(dir, "socket"), filepath.Join(dir, "tools")
			require.NoError(t, os.MkdirAll(socketDir, 0700))
			require.NoError(t, os.MkdirAll(tools, 0700))
			// Rewrite only installation paths; exercise the real launcher logic
			// with disposable processes, including its traps and daemon lock.
			raw, err := os.ReadFile("node-daemon.sh")
			require.NoError(t, err)
			script := strings.NewReplacer("/run/fast-sandbox/overlaybd", socketDir, "/opt/fast-sandbox/oci/current/bin", tools).Replace(string(raw))
			launcher := filepath.Join(dir, "launcher.sh")
			require.NoError(t, os.WriteFile(launcher, []byte(script), 0600))
			for name, contents := range map[string]string{
				"overlaybd-ublkd": `#!/bin/sh
echo $$ > "$TEST_NODE_DIR/daemon.pid"
printf '%s\n' "$@" > "$TEST_NODE_DIR/daemon.args"
echo "$2" > "$TEST_NODE_DIR/daemon.sock"
if [ "$TEST_NODE_MODE" = daemon-exit ]; then exit 7; fi
if [ -S "$TEST_NODE_DIR/socket/ready.sock" ]; then
  mv "$TEST_NODE_DIR/socket/ready.sock" "$2"
fi
exec /bin/sleep 60
`,
				"fsb-vm": `#!/bin/sh
echo attempt >> "$TEST_NODE_DIR/attempts"
if [ "$TEST_NODE_MODE" = attestation-retry ] && [ "$(wc -l < "$TEST_NODE_DIR/attempts")" -lt 3 ]; then exit 9; fi
echo record > "$TEST_NODE_DIR/socket/ublkd.sock.qualification.json"
if [ "$TEST_NODE_MODE" = attestation-failure ]; then exit 9; fi
`,
				"sleep": "#!/bin/sh\nexit 0\n",
			} {
				require.NoError(t, os.WriteFile(filepath.Join(tools, name), []byte(contents), 0755))
			}
			if mode == "success" || mode == "attestation-retry" || mode == "attestation-failure" {
				// Startup removes old sockets, so the fake daemon publishes this one.
				listener, err := net.Listen("unix", filepath.Join(socketDir, "ready.sock"))
				require.NoError(t, err)
				defer listener.Close()
			}
			// Fast polling must still yield to the daemon before the timeout.
			if mode != "socket-timeout" {
				require.NoError(t, os.WriteFile(filepath.Join(tools, "sleep"), []byte("#!/bin/sh\nexec /bin/sleep 0.01\n"), 0755))
			}
			logPath := filepath.Join(dir, "launcher.log")
			log, err := os.Create(logPath)
			require.NoError(t, err)
			defer log.Close()
			ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
			defer cancel()
			command := exec.CommandContext(ctx, "sh", launcher)
			command.Env = append(os.Environ(), "TEST_NODE_DIR="+dir, "TEST_NODE_MODE="+mode, "FAST_SANDBOX_STATE_ROOT="+filepath.Join(dir, "state"), "PATH="+tools+":"+os.Getenv("PATH"))
			command.Stdout, command.Stderr = log, log
			require.NoError(t, command.Start())
			t.Cleanup(func() {
				if command.ProcessState != nil {
					return
				}
				_ = command.Process.Kill()
				if raw, err := os.ReadFile(filepath.Join(dir, "daemon.pid")); err == nil {
					if pid, err := strconv.Atoi(strings.TrimSpace(string(raw))); err == nil {
						_ = syscall.Kill(pid, syscall.SIGKILL)
					}
				}
				_ = command.Wait()
			})
			if mode == "daemon-exit" {
				var exit *exec.ExitError
				require.ErrorAs(t, command.Wait(), &exit)
				require.Equal(t, 7, exit.ExitCode(), "must propagate the daemon failure, not a timeout")
				require.NoFileExists(t, filepath.Join(socketDir, "ublkd.sock.qualification.json"))
				return
			}
			record := filepath.Join(socketDir, "ublkd.sock.qualification.json")
			require.Eventually(t, func() bool {
				if mode == "success" || mode == "attestation-retry" {
					_, err := os.Stat(record)
					return err == nil
				}
				raw, _ := os.ReadFile(logPath)
				return strings.Contains(string(raw), "RootfsOnly qualification unavailable")
			}, 5*time.Second, 10*time.Millisecond)
			if mode != "success" && mode != "attestation-retry" {
				require.NoFileExists(t, record, "failed attestation must revoke even a partial record")
			}
			if mode == "attestation-retry" || mode == "attestation-failure" {
				attempts, err := os.ReadFile(filepath.Join(dir, "attempts"))
				require.NoError(t, err)
				require.Equal(t, 3, strings.Count(string(attempts), "attempt\n"))
			}
			pidRaw, err := os.ReadFile(filepath.Join(dir, "daemon.pid"))
			require.NoError(t, err)
			pid, err := strconv.Atoi(strings.TrimSpace(string(pidRaw)))
			require.NoError(t, err)
			require.NoError(t, syscall.Kill(pid, 0), "healthy storage must survive qualification failure")
			require.NoError(t, command.Process.Signal(syscall.SIGTERM))
			var exit *exec.ExitError
			require.ErrorAs(t, command.Wait(), &exit)
			require.Equal(t, 143, exit.ExitCode(), "launcher must preserve termination status")
			require.NoFileExists(t, record, "shutdown must revoke attestation")
			require.Error(t, syscall.Kill(pid, 0), "shutdown must stop the owned daemon")
		})
	}
}

func TestNodeDaemonRecoveryFlagsAndAttestationWindow(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("node launcher requires Linux flock and process signals")
	}
	raw, err := os.ReadFile("node-daemon.sh")
	require.NoError(t, err)

	for _, tc := range []struct {
		name        string
		env         []string
		wantErr     string
		wantArgs    []string
		publishPoll int
	}{
		{
			name:     "defaults enable auto recovery",
			wantArgs: []string{"--recovery", "auto", "--recovery-timeout", "60"},
		},
		{
			name:     "explicit off mode",
			env:      []string{"OVERLAYBD_RECOVERY_MODE=off", "OVERLAYBD_RECOVERY_TIMEOUT=15"},
			wantArgs: []string{"--recovery", "off", "--recovery-timeout", "15"},
		},
		{
			name:        "attestation waits past legacy 100-poll limit during recovery",
			env:         []string{"OVERLAYBD_RECOVERY_MODE=auto", "OVERLAYBD_RECOVERY_TIMEOUT=5"},
			wantArgs:    []string{"--recovery", "auto", "--recovery-timeout", "5"},
			publishPoll: 120,
		},
		{
			name:    "invalid mode rejected",
			env:     []string{"OVERLAYBD_RECOVERY_MODE=bogus"},
			wantErr: "OVERLAYBD_RECOVERY_MODE must be off, auto, or manual",
		},
		{
			name:    "invalid timeout rejected",
			env:     []string{"OVERLAYBD_RECOVERY_TIMEOUT=0"},
			wantErr: "OVERLAYBD_RECOVERY_TIMEOUT must be an integer between 1 and 600",
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			socketDir, tools := filepath.Join(dir, "socket"), filepath.Join(dir, "tools")
			require.NoError(t, os.MkdirAll(socketDir, 0700))
			require.NoError(t, os.MkdirAll(tools, 0700))
			script := strings.NewReplacer("/run/fast-sandbox/overlaybd", socketDir, "/opt/fast-sandbox/oci/current/bin", tools).Replace(string(raw))
			launcher := filepath.Join(dir, "launcher.sh")
			require.NoError(t, os.WriteFile(launcher, []byte(script), 0600))

			sleepScript := "#!/bin/sh\nexec /bin/sleep 0.01\n"
			if tc.publishPoll > 0 {
				sleepScript = fmt.Sprintf(`#!/bin/sh
n=0
if [ -f "$TEST_NODE_DIR/polls" ]; then n=$(cat "$TEST_NODE_DIR/polls"); fi
n=$((n + 1))
echo "$n" > "$TEST_NODE_DIR/polls"
if [ "$n" -eq %d ] && [ -S "$TEST_NODE_DIR/socket/ready.sock" ] && [ -f "$TEST_NODE_DIR/daemon.sock" ]; then
  mv "$TEST_NODE_DIR/socket/ready.sock" "$(cat "$TEST_NODE_DIR/daemon.sock")"
fi
exit 0
`, tc.publishPoll)
			}
			daemonScript := `#!/bin/sh
echo $$ > "$TEST_NODE_DIR/daemon.pid"
printf '%s\n' "$@" > "$TEST_NODE_DIR/daemon.args"
echo "$2" > "$TEST_NODE_DIR/daemon.sock"
if [ -z "${TEST_DEFER_PUBLISH:-}" ] && [ -S "$TEST_NODE_DIR/socket/ready.sock" ]; then
  mv "$TEST_NODE_DIR/socket/ready.sock" "$2"
fi
exec /bin/sleep 60
`
			for name, contents := range map[string]string{
				"overlaybd-ublkd": daemonScript,
				"fsb-vm":          "#!/bin/sh\necho record > \"$TEST_NODE_DIR/socket/ublkd.sock.qualification.json\"\n",
				"sleep":           sleepScript,
			} {
				require.NoError(t, os.WriteFile(filepath.Join(tools, name), []byte(contents), 0755))
			}
			if tc.wantErr == "" {
				listener, err := net.Listen("unix", filepath.Join(socketDir, "ready.sock"))
				require.NoError(t, err)
				defer listener.Close()
			}
			ctx, cancel := context.WithTimeout(t.Context(), 10*time.Second)
			defer cancel()
			command := exec.CommandContext(ctx, "sh", launcher)
			env := append(os.Environ(), "TEST_NODE_DIR="+dir, "FAST_SANDBOX_STATE_ROOT="+filepath.Join(dir, "state"), "PATH="+tools+":"+os.Getenv("PATH"))
			if tc.publishPoll > 0 {
				env = append(env, "TEST_DEFER_PUBLISH=1")
			}
			command.Env = append(env, tc.env...)
			if tc.wantErr != "" {
				out, err := command.CombinedOutput()
				require.Error(t, err)
				require.Contains(t, string(out), tc.wantErr)
				require.NoFileExists(t, filepath.Join(dir, "daemon.pid"))
				return
			}
			logPath := filepath.Join(dir, "launcher.log")
			log, err := os.Create(logPath)
			require.NoError(t, err)
			defer log.Close()
			command.Stdout, command.Stderr = log, log
			require.NoError(t, command.Start())
			t.Cleanup(func() {
				if command.ProcessState != nil {
					return
				}
				_ = command.Process.Kill()
				if pidRaw, err := os.ReadFile(filepath.Join(dir, "daemon.pid")); err == nil {
					if pid, err := strconv.Atoi(strings.TrimSpace(string(pidRaw))); err == nil {
						_ = syscall.Kill(pid, syscall.SIGKILL)
					}
				}
				_ = command.Wait()
			})
			record := filepath.Join(socketDir, "ublkd.sock.qualification.json")
			require.Eventually(t, func() bool {
				_, err := os.Stat(record)
				return err == nil
			}, 5*time.Second, 10*time.Millisecond)
			argsRaw, err := os.ReadFile(filepath.Join(dir, "daemon.args"))
			require.NoError(t, err)
			args := strings.Split(strings.TrimSpace(string(argsRaw)), "\n")
			for i := 0; i < len(tc.wantArgs); i += 2 {
				idx := -1
				for j, arg := range args {
					if arg == tc.wantArgs[i] {
						idx = j
						break
					}
				}
				require.NotEqual(t, -1, idx, "missing flag %s in %v", tc.wantArgs[i], args)
				require.Less(t, idx+1, len(args))
				require.Equal(t, tc.wantArgs[i+1], args[idx+1])
			}
			sockRaw, err := os.ReadFile(filepath.Join(dir, "daemon.sock"))
			require.NoError(t, err)
			bootSock := strings.TrimSpace(string(sockRaw))
			linkTarget, err := os.Readlink(filepath.Join(socketDir, "ublkd.sock"))
			require.NoError(t, err)
			require.Equal(t, filepath.Base(bootSock), linkTarget)
			require.NoError(t, command.Process.Signal(syscall.SIGTERM))
			var exit *exec.ExitError
			require.ErrorAs(t, command.Wait(), &exit)
			require.Equal(t, 143, exit.ExitCode())
			require.NoFileExists(t, bootSock)
		})
	}
}

func TestNodeDaemonStateSurvivesCacheEviction(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("node launcher requires Linux flock and process signals")
	}
	for _, mode := range []string{"fresh", "legacy", "partial-migration", "explicit-tag"} {
		t.Run(mode, func(t *testing.T) {
			dir := t.TempDir()
			socketDir, tools := filepath.Join(dir, "socket"), filepath.Join(dir, "tools")
			stateRoot := filepath.Join(dir, "state")
			cache := filepath.Join(stateRoot, "overlaybd", "cache")
			daemonState := filepath.Join(stateRoot, "overlaybd", "daemon")
			legacy := filepath.Join(cache, "daemon")
			expectedRecord := "fresh-device-record"
			require.NoError(t, os.MkdirAll(socketDir, 0700))
			require.NoError(t, os.MkdirAll(tools, 0700))
			if mode == "legacy" || mode == "partial-migration" {
				expectedRecord = "retained-device-record"
				require.NoError(t, os.MkdirAll(filepath.Join(legacy, "state"), 0700))
				tagDir := legacy
				if mode == "partial-migration" {
					tagDir = daemonState
					require.NoError(t, os.MkdirAll(tagDir, 0700))
				}
				require.NoError(t, os.WriteFile(filepath.Join(tagDir, "instance-id"), []byte("original-node-tag\n"), 0600))
				require.NoError(t, os.WriteFile(filepath.Join(legacy, "state", "17.json"), []byte("retained-device-record"), 0600))
			}

			raw, err := os.ReadFile("node-daemon.sh")
			require.NoError(t, err)
			script := strings.NewReplacer("/run/fast-sandbox/overlaybd", socketDir, "/opt/fast-sandbox/oci/current/bin", tools).Replace(string(raw))
			launcher := filepath.Join(dir, "launcher.sh")
			require.NoError(t, os.WriteFile(launcher, []byte(script), 0600))
			// Emulate the daemon's state-dir option, including its legacy default.
			// The launcher performs the real metadata migration.
			daemon := `#!/bin/sh
printf '%s\n' "$@" > "$TEST_NODE_DIR/daemon.args"
cache=
state=
while [ "$#" -gt 0 ]; do
  case "$1" in
    --cache-dir) cache=$2; shift ;;
    --state-dir) state=$2; shift ;;
  esac
  shift
done
state=${state:-"$cache/daemon/state"}
mkdir -p "$state"
if [ ! -f "$state/17.json" ]; then
  printf '%s' fresh-device-record > "$state/17.json"
fi
`
			require.NoError(t, os.WriteFile(filepath.Join(tools, "overlaybd-ublkd"), []byte(daemon), 0755))
			require.NoError(t, os.WriteFile(filepath.Join(tools, "fsb-vm"), []byte("#!/bin/sh\nexit 0\n"), 0755))

			run := func() []string {
				ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
				defer cancel()
				command := exec.CommandContext(ctx, "sh", launcher)
				command.Env = append(os.Environ(), "TEST_NODE_DIR="+dir, "FAST_SANDBOX_STATE_ROOT="+stateRoot,
					"OVERLAYBD_INSTANCE_TAG=", "PATH="+tools+":"+os.Getenv("PATH"))
				if mode == "explicit-tag" {
					command.Env = append(command.Env, "OVERLAYBD_INSTANCE_TAG=operator-tag")
				}
				output, err := command.CombinedOutput()
				require.NoError(t, err, string(output))
				args, err := os.ReadFile(filepath.Join(dir, "daemon.args"))
				require.NoError(t, err)
				return strings.Split(strings.TrimSpace(string(args)), "\n")
			}
			arg := func(args []string, flag string) string {
				index := slices.Index(args, flag)
				require.GreaterOrEqual(t, index, 0, "missing flag %s in %v", flag, args)
				require.Less(t, index+1, len(args))
				return args[index+1]
			}

			first := run()
			require.Equal(t, filepath.Join(daemonState, "state"), arg(first, "--state-dir"))
			require.Equal(t, cache, arg(first, "--cache-dir"))
			tag := arg(first, "--instance-tag")
			require.NotEmpty(t, tag)
			if mode == "legacy" || mode == "partial-migration" {
				require.Equal(t, "original-node-tag", tag)
			}
			if mode == "explicit-tag" {
				require.Equal(t, "operator-tag", tag)
			}
			record := filepath.Join(daemonState, "state", "17.json")
			require.FileExists(t, record)
			restarted := run()
			require.Equal(t, tag, arg(restarted, "--instance-tag"))
			require.NoError(t, os.RemoveAll(cache))
			second := run()
			require.Equal(t, tag, arg(second, "--instance-tag"))
			require.Equal(t, filepath.Join(daemonState, "state"), arg(second, "--state-dir"))
			data, err := os.ReadFile(record)
			require.NoError(t, err)
			require.Equal(t, expectedRecord, string(data))
			// Older recovery-enabled launchers still find the same metadata.
			data, err = os.ReadFile(filepath.Join(legacy, "state", "17.json"))
			require.NoError(t, err)
			require.Equal(t, expectedRecord, string(data))
			if mode != "explicit-tag" {
				data, err = os.ReadFile(filepath.Join(legacy, "instance-id"))
				require.NoError(t, err)
				require.Equal(t, tag, strings.TrimSpace(string(data)))
			}
		})
	}
}

func TestNodeToolInstallVerifiesBeforePublishing(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("installer uses GNU mv, as in the runtime image")
	}
	source, target := filepath.Join(t.TempDir(), "bundle"), filepath.Join(t.TempDir(), "tools")
	require.NoError(t, os.MkdirAll(filepath.Join(source, "bin"), 0755))
	payload := []byte("#!/bin/sh\necho first\n")
	install := func() ([]byte, error) { return exec.Command("sh", "install-tools.sh", source, target).CombinedOutput() }
	write := func(data []byte) string {
		require.NoError(t, os.WriteFile(filepath.Join(source, "bin/fsb-vm"), data, 0755))
		sums := []byte(fmt.Sprintf("%x  bin/fsb-vm\n", sha256.Sum256(data)))
		require.NoError(t, os.WriteFile(filepath.Join(source, "SHA256SUMS"), sums, 0644))
		revision := fmt.Sprintf("%x", sha256.Sum256(sums))
		require.NoError(t, os.WriteFile(filepath.Join(source, "REVISION"), []byte(revision+"\n"), 0644))
		return revision
	}
	first := write(payload)
	output, err := install()
	require.NoError(t, err, string(output))
	current, err := os.Readlink(filepath.Join(target, "current"))
	require.NoError(t, err)
	require.Equal(t, "releases/"+first, current)
	require.NoError(t, os.WriteFile(filepath.Join(source, "bin/fsb-vm"), []byte("corrupt"), 0755))
	_, err = install()
	require.Error(t, err)
	current, err = os.Readlink(filepath.Join(target, "current"))
	require.NoError(t, err)
	require.Equal(t, "releases/"+first, current)
	second := write([]byte("#!/bin/sh\necho second\n"))
	output, err = install()
	require.NoError(t, err, string(output))
	current, err = os.Readlink(filepath.Join(target, "current"))
	require.NoError(t, err)
	require.Equal(t, "releases/"+second, current)
	retained, err := os.ReadFile(filepath.Join(target, "releases", first, "bin/fsb-vm"))
	require.NoError(t, err)
	require.Equal(t, payload, retained)
}
