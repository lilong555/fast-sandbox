// SPDX-License-Identifier: Apache-2.0
package cube

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"io"
	"net"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/stretchr/testify/require"
	"github.com/tencentcloud/CubeSandbox/CubeMaster/pkg/service/sandbox/createoperation"
	"github.com/tencentcloud/CubeSandbox/CubeMaster/pkg/service/sandbox/types"
	"github.com/tencentcloud/CubeSandbox/pkgs/CubeLog"
	"gorm.io/driver/mysql"
	"gorm.io/driver/postgres"
	"gorm.io/gorm"
)

func TestCreateReplica(t *testing.T) {
	if os.Getenv("REPLICA_TEST") != "local-only" {
		t.Skip()
	}
	gin.SetMode(gin.ReleaseMode)
	var dial gorm.Dialector
	if os.Getenv("DIALECT") == "mysql" {
		dial = mysql.Open(os.Getenv("CUBE_TEST_CREATE_MYSQL_DSN"))
	} else {
		dial = postgres.Open(os.Getenv("CUBE_TEST_CREATE_POSTGRES_DSN"))
	}
	db, err := gorm.Open(dial, &gorm.Config{QueryFields: os.Getenv("DIALECT") == "postgres"})
	require.NoError(t, err)
	conn, err := db.DB()
	require.NoError(t, err)
	defer conn.Close()
	limit, err := strconv.Atoi(os.Getenv("CONNECTIONS"))
	require.NoError(t, err)
	conn.SetMaxOpenConns(limit)
	conn.SetMaxIdleConns(limit)
	createOperationDB = func() *gorm.DB { return db }
	nodes := strings.Split(os.Getenv("ENDPOINTS"), ",")
	for _, node := range nodes {
		require.True(t, strings.HasPrefix(node, "http://127.0.0.1:"))
	}
	var cursor atomic.Uint64
	start, err := strconv.Atoi(os.Getenv("START_ID"))
	require.NoError(t, err)
	cursor.Store(uint64(start))
	transport := &http.Transport{MaxIdleConns: 128, MaxIdleConnsPerHost: 128}
	defer transport.CloseIdleConnections()
	client := http.Client{Transport: transport, Timeout: 10 * time.Second}
	installKeyedCreateRunner(t, func(ctx context.Context, req *types.CreateCubeSandboxReq) *types.CreateCubeSandboxRes {
		idx := (cursor.Add(1) - 1) % uint64(len(nodes))
		node := "node-" + strconv.Itoa(int(idx))
		failure := func() *types.CreateCubeSandboxRes {
			return &types.CreateCubeSandboxRes{RequestID: req.RequestID, Ret: &types.Ret{RetCode: 503}}
		}
		var id string
		if op := createoperation.FromContext(ctx); op != nil {
			if err := op.Dispatch(ctx, node, "127.0.0.1"); err != nil {
				return failure()
			}
			id = op.SandboxID()
		} else {
			var uid [16]byte
			if _, err := rand.Read(uid[:]); err != nil {
				return failure()
			}
			id = hex.EncodeToString(uid[:])
		}
		w, err := http.NewRequestWithContext(ctx, "POST", nodes[idx], strings.NewReader(id))
		if err != nil {
			return failure()
		}
		resp, err := client.Do(w)
		if err != nil {
			return failure()
		}
		defer resp.Body.Close()
		b, err := io.ReadAll(resp.Body)
		if err != nil || resp.StatusCode != 200 || string(b) != id {
			return failure()
		}
		return &types.CreateCubeSandboxRes{RequestID: req.RequestID, SandboxID: id, HostID: node, HostIP: "127.0.0.1", Ret: &types.Ret{RetCode: 200}}
	})
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	require.NoError(t, err)
	router := keyedCreateRouter()
	server := &http.Server{ReadHeaderTimeout: 3 * time.Second, Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		router.ServeHTTP(w, r.WithContext(CubeLog.WithRequestTrace(r.Context(), &CubeLog.RequestTrace{})))
	})}
	done := make(chan error, 1)
	go func() { done <- server.Serve(listener) }()
	require.NoError(t, os.WriteFile(os.Getenv("PORT_FILE"), []byte("http://"+listener.Addr().String()), 0600))
	_, err = io.Copy(io.Discard, os.Stdin)
	require.NoError(t, err)
	stop, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	require.NoError(t, server.Shutdown(stop))
	require.ErrorIs(t, <-done, http.ErrServerClosed)
	require.Equal(t, 0, conn.Stats().InUse)
}
