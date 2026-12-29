use sglang_api_types::api::v1::GetServerInfoResponse;
use std::io::{self, BufRead};

fn main() {
    for line in io::stdin().lock().lines() {
        let input = line.unwrap();
        let parsed = serde_json::from_str::<GetServerInfoResponse>(&input);
        match parsed {
            Ok(v) => println!("{}", serde_json::to_string(&v).unwrap()),
            Err(_) => println!("null"),
        }
    }
}
