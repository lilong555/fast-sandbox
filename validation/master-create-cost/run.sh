#!/bin/bash
set -euo pipefail
unset GH_TOKEN GITHUB_TOKEN
test "$GITHUB_REPOSITORY" = lilong555/fast-sandbox
test "$RUNNER_ENVIRONMENT" = github-hosted
test "$RUNNER_ARCH" = X64
probe="$GITHUB_WORKSPACE/validation/master-create-cost"
cd "$GITHUB_WORKSPACE/source"
test "$(git rev-parse HEAD)" = 79493324ff2da5a01f84c66c6be23170eb1a8597
git fetch -q --no-tags --depth=1 origin 17b9018af0481e320b0092173f8e8070a36aa187 e60c4e5844649f7518011cd8bb3aeaaddbca4712
git diff --binary --full-index 17b9018af0481e320b0092173f8e8070a36aa187 HEAD > "$RUNNER_TEMP/bundle.diff"
git switch --quiet --detach e60c4e5844649f7518011cd8bb3aeaaddbca4712
git apply --3way --index "$RUNNER_TEMP/bundle.diff"
test "$(git write-tree)" = 2a9518a9c95a8ebc7ff089a465660afc30201456
echo "SOURCES $(git rev-parse HEAD) $(git write-tree)"
go version
nproc
lscpu |grep -E 'Vendor ID:|Model name:'
cd CubeMaster
export GOMAXPROCS=3 GOWORK=off
go mod download
go mod verify
test ! -f pkg/service/httpservice/cube/replica_test.go
cp "$probe/replica.go" pkg/service/httpservice/cube/replica_test.go
trap 'rm -f pkg/service/httpservice/cube/replica_test.go' EXIT
go test -c -o "$RUNNER_TEMP/master.test" ./pkg/service/httpservice/cube
go build -o "$RUNNER_TEMP/load" "$probe/load.go"
rm pkg/service/httpservice/cube/replica_test.go
trap - EXIT
git diff --exit-code
name="matrix-$DIALECT"
auth="$(openssl rand -hex 20)"
echo "::add-mask::$auth"
case "$DIALECT" in
    mysql)
        export MYSQL_ROOT_PASSWORD="$auth" MYSQL_DATABASE=trial
        docker run --name "$name" --rm -d -p 127.0.0.1:13306:3306 -e MYSQL_ROOT_PASSWORD -e MYSQL_DATABASE mysql:8.0 --max-connections=128 > /dev/null
        export CUBE_TEST_CREATE_MYSQL_DSN="root:$auth@tcp(127.0.0.1:13306)/trial?parseTime=true&multiStatements=true&charset=utf8mb4&timeout=10s"
        sql(){ docker exec -e MYSQL_PWD="$auth" "$name" mysql -u root -D trial -sN -e "$1" ; }
        ;;
    postgres)
        export POSTGRES_PASSWORD="$auth" POSTGRES_DB=trial
        docker run --name "$name" --rm -d -p 127.0.0.1:15432:5432 -e POSTGRES_PASSWORD -e POSTGRES_DB postgres:16 >/dev/null
        export CUBE_TEST_CREATE_POSTGRES_DSN="user=postgres host=127.0.0.1 port=15432 password=$auth dbname=trial sslmode=disable"
        sql(){ docker exec -e PGPASSWORD="$auth" "$name" psql -U postgres -d trial -Atq -v ON_ERROR_STOP=1 -c "$1" ; }
        ;;
    *) exit 3;;
esac
cleanup(){ docker rm -f "$name" >/dev/null; }
trap cleanup EXIT
for _ in $(seq 1 75); do
    if sql 'SELECT 1' >/dev/null 2>&1; then break; fi
    sleep 1
done
sql 'SELECT version()'
cd pkg/service/httpservice/cube
"$RUNNER_TEMP/master.test" -test.run="^TestKeyedCreateRealDatabases$/$DIALECT" -test.v -test.timeout=2m |tee "$RUNNER_TEMP/migrations.log"
grep -F -- "--- PASS: TestKeyedCreateRealDatabases/$DIALECT" "$RUNNER_TEMP/migrations.log"
sql 'DELETE FROM sandbox_create_operation'
mkdir -p "$RUNNER_TEMP/data"
export GOMAXPROCS=2
"$RUNNER_TEMP/load"
report=$(sql "SELECT count(*) FROM sandbox_create_operation WHERE state='succeeded'")
echo "SUCCESS_ROWS $report"
test "$report" = "$((6*(128+3*1025)))"
test "$(sql "SELECT count(*) FROM sandbox_create_operation WHERE state<>'succeeded'")" = 0
test "$(sql 'SELECT count(distinct sandbox_id) FROM sandbox_create_operation')" = "$report"
sql 'DELETE FROM sandbox_create_operation'
test "$(sql 'SELECT count(*) FROM sandbox_create_operation')" = 0
cleanup
trap - EXIT
echo "DB_CLEAN $DIALECT"
