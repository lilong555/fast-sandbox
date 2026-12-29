mod bun_delivery {
    use super::*;
    use crate::engine::dns::common::transport::Transport;
    use crate::engine::dns::forwarder::DnsForwarder;
    use crate::netstack::poll::GatewayIps;
    use hickory_net::proto::op::Message;
    use hickory_net::proto::rr::{RData, Record, RecordType, rdata::A};
    use hickory_net::proto::serialize::binary::{BinDecodable, BinEncodable};
    use std::{env, net::Ipv4Addr, time::Instant};
    use tokio::net::UdpSocket;

    fn value(name: &str) -> String {
        env::var(name).unwrap()
    }

    #[tokio::test]
    async fn bun_client_reconnects() {
        assert_eq!(value("BUN_TEST_NET"), "isolated");
        let _ = rustls::crypto::ring::default_provider().install_default();
        let mode = value("CASE");
        let previous = Ipv4Addr::new(93, 184, 216, 34);
        let next = Ipv4Addr::new(93, 184, 216, 35);
        let ttl = if mode == "long" { 60 } else { 1u32 };
        let rotate = mode.starts_with("rotate");
        let strict = !mode.ends_with("grace");
        let authority = UdpSocket::bind("127.0.0.1:0").await.unwrap();
        let address = authority.local_addr().unwrap();
        let up = Arc::new(AtomicUsize::new(0));
        let count = up.clone();
        let worker = tokio::spawn(async move {
            let mut bytes = [0; 4096];
            loop {
                let (n, peer) = authority.recv_from(&mut bytes).await.unwrap();
                let q = Message::from_bytes(&bytes[..n]).unwrap();
                let mut r = Message::response(q.metadata.id, q.metadata.op_code);
                r.metadata.recursion_available = true;
                let question = q.queries[0].clone();
                r.add_query(question.clone());
                assert_eq!(
                    question.name().to_string().to_ascii_lowercase(),
                    "example.com."
                );
                if question.query_type() == RecordType::A {
                    let seq = count.fetch_add(1, Ordering::SeqCst);
                    let ip = if rotate && seq > 0 { next } else { previous };
                    r.add_answer(Record::from_rdata(
                        question.name().clone(),
                        ttl,
                        RData::A(A::from(ip)),
                    ));
                }
                authority
                    .send_to(&r.to_bytes().unwrap(), peer)
                    .await
                    .unwrap();
            }
        });
        let shared = Arc::new(SharedState::new(8));
        let forwarder = DnsForwarder::for_proxy_test(
            shared.clone(),
            GatewayIps {
                ipv4: Some(Ipv4Addr::new(10, 0, 0, 1)),
                ipv6: None,
            },
            Some(address),
        )
        .await;
        let (_dns, handle) = tokio::sync::watch::channel(Some(forwarder.clone()));
        let guest = Arc::new(AtomicUsize::new(0));
        let gs = guest.clone();
        let stub = UdpSocket::bind("127.0.0.1:53").await.unwrap();
        let dns = tokio::spawn(async move {
            let mut bytes = [0; 4096];
            loop {
                let (n, peer) = stub.recv_from(&mut bytes).await.unwrap();
                let q = Message::from_bytes(&bytes[..n]).unwrap();
                if q.queries[0].query_type() == RecordType::A {
                    gs.fetch_add(1, Ordering::SeqCst);
                }
                let ans = forwarder
                    .forward(&bytes[..n], None, Transport::Udp, None)
                    .await
                    .unwrap();
                stub.send_to(&ans, peer).await.unwrap();
            }
        });
        let mut cfg = host_bound_secret_config();
        cfg.passthrough_hosts = Some(vec![HostPattern::Any]);
        let state = test_tls_state(cfg);
        let capath = std::path::PathBuf::from(value("TMPDIR")).join("fixture-ca.crt");
        std::fs::write(&capath, state.intercept_ca.cert_pem()).unwrap();
        let listener = TcpListener::bind("0.0.0.0:443").await.unwrap();
        let upstream = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let dest = upstream.local_addr().unwrap();
        let offsets = if mode == "short" {
            "0,2500,8000,17000,27000,33000,35500"
        } else {
            "0,2500,5000"
        };
        let mut client = tokio::process::Command::new(value("BUN_BIN"))
            .arg(value("BUN_SCRIPT"))
            .env_clear()
            .env("TEST_CA", &capath)
            .env("HOME", value("TMPDIR"))
            .env("OFFSETS", offsets)
            .kill_on_drop(true)
            .spawn()
            .unwrap();
        let start = Instant::now();
        let mut codes = Vec::new();
        for (index, _) in offsets.split(',').enumerate() {
            let (stream, _) = tokio::select! {
                result=listener.accept()=>result.unwrap(),
                code=client.wait()=>panic!("Bun exited before connection {index}: {code:?}"),
                _=tokio::time::sleep(Duration::from_secs(16))=>panic!("timeout on {index}"),
            };
            let guest_dst = stream.local_addr().unwrap();
            assert!([previous.into(), next.into()].contains(&guest_dst.ip()));
            let (mut rx, mut tx) = stream.into_split();
            shared.cleanup_resolved_hostnames();
            let valid = shared.any_resolved_hostname(guest_dst.ip(), |name| name == "example.com");
            let (ask, read) = mpsc::channel(16);
            let (write, mut ret) = mpsc::channel(16);
            let proxy = TlsProxy::new(
                None,
                guest_dst,
                UpstreamTcpTarget::direct(dest),
                read,
                write,
                shared.clone(),
                state.clone(),
                Arc::new(NetworkPolicy::allow_all()),
                strict,
                Arc::new(ProxyConnectState::new()),
                None,
                handle.clone(),
            );
            let relay = tokio::spawn(proxy.try_run());
            let send = tokio::spawn(async move {
                let mut buf = [0; 16384];
                while let Ok(n) = rx.read(&mut buf).await {
                    if n == 0 || ask.send(Bytes::copy_from_slice(&buf[..n])).await.is_err() {
                        break;
                    }
                }
            });
            let receive = tokio::spawn(async move {
                while let Some(packet) = ret.recv().await {
                    if tx.write_all(&packet).await.is_err() {
                        break;
                    }
                }
                let _ = tx.shutdown().await;
            });
            let code = tokio::time::timeout(Duration::from_secs(8), async {
                let (s, _) = upstream.accept().await.unwrap();
                let mut target = TlsAcceptor::from(upstream_server_config())
                    .accept(s)
                    .await
                    .unwrap();
                let mut buf = Vec::new();
                loop {
                    let mut chunk = [0; 4096];
                    let n = target.read(&mut chunk).await.unwrap();
                    assert!(n > 0 && buf.len() < 16384);
                    buf.extend_from_slice(&chunk[..n]);
                    if buf.windows(4).any(|x| x == b"\r\n\r\n") {
                        break;
                    }
                }
                let fields = std::str::from_utf8(&buf).unwrap();
                assert!(fields.starts_with(&format!("GET /{index} HTTP/1.1")));
                let seen: Vec<_> = fields
                    .lines()
                    .filter_map(|line| line.split_once(':'))
                    .filter(|(k, _)| k.eq_ignore_ascii_case("authorization"))
                    .map(|(_, v)| v.trim())
                    .collect();
                assert_eq!(seen.len(), 1);
                let code = match seen[0] {
                    "Bearer real-secret-value" => 200,
                    "Bearer $MSB_KEY" => 401,
                    _ => panic!("unexpected test value"),
                };
                let status = if code == 200 {
                    "200 OK"
                } else {
                    "401 Unauthorized"
                };
                target
                    .write_all(
                        format!(
                            "HTTP/1.1 {status}\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok"
                        )
                        .as_bytes(),
                    )
                    .await
                    .unwrap();
                target.shutdown().await.unwrap();
                code
            })
            .await
            .expect("upstream timed out");
            tokio::time::timeout(Duration::from_secs(4), async {
                let _ = relay.await.unwrap();
                receive.await.unwrap();
                send.await.unwrap();
            })
            .await
            .expect("connection cleanup timed out");
            codes.push(code);
            println!(
                "SAMPLE {mode} {index} {} {} {valid} {} {} {code}",
                start.elapsed().as_millis(),
                guest_dst.ip(),
                guest.load(Ordering::SeqCst),
                up.load(Ordering::SeqCst)
            );
        }
        let rc = tokio::time::timeout(Duration::from_secs(3), client.wait())
            .await
            .unwrap()
            .unwrap();
        assert!(rc.success());
        worker.abort();
        dns.abort();
        let _ = worker.await;
        let _ = dns.await;
        std::fs::remove_file(&capath).unwrap();
        assert_eq!(codes[0], 200);
        println!("BUN_TEST_END {mode} {codes:?}");
    }
}
