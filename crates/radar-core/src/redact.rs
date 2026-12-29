/// 对命令行中的敏感令牌/密码进行脱敏处理，确保本地日志和报告不泄露凭据。
pub fn redact_cmdline(cmd: &str) -> String {
    if cmd.is_empty() {
        return String::new();
    }

    let sensitive_keys = [
        "token",
        "password",
        "passwd",
        "secret",
        "api_key",
        "apikey",
        "api-key",
        "access_key",
        "auth",
        "bearer",
        "csrf",
        "cookie",
        "private_key",
    ];

    let tokens: Vec<&str> = cmd.split_whitespace().collect();
    let mut out = Vec::with_capacity(tokens.len());
    let mut redact_next = false;

    for tok in tokens {
        if redact_next {
            out.push("[REDACTED]".to_string());
            redact_next = false;
            continue;
        }

        let lower = tok.to_ascii_lowercase();

        // Bearer <value>
        if lower == "bearer" {
            out.push(tok.to_string());
            redact_next = true;
            continue;
        }

        // KEY=VALUE or --api-key=VALUE or token:value
        if let Some(pos) = tok.find('=') {
            let key = &tok[..pos];
            let key_lower = key.to_ascii_lowercase();
            let clean_key = key_lower.trim_start_matches('-').trim_start_matches('/');
            if sensitive_keys.iter().any(|s| clean_key.contains(s)) {
                out.push(format!("{key}=[REDACTED]"));
                continue;
            }
        }

        // --token VALUE / -p VALUE
        let clean_flag = lower.trim_start_matches('-').trim_start_matches('/');
        if tok.starts_with('-')
            && sensitive_keys
                .iter()
                .any(|s| clean_flag == *s || clean_flag.ends_with(s))
        {
            out.push(tok.to_string());
            redact_next = true;
            continue;
        }

        // sk-... / ghp_... / AIza...
        if tok.starts_with("sk-") && tok.len() > 20
            || tok.starts_with("ghp_") && tok.len() > 20
            || tok.starts_with("AIza") && tok.len() > 20
        {
            out.push("[REDACTED]".to_string());
            continue;
        }

        out.push(tok.to_string());
    }

    out.join(" ")
}

/// 截断用于表格和报告展示的命令行摘要
pub fn truncate_cmd(cmd: &str, max_chars: usize) -> String {
    let mut iter = cmd.chars();
    let collected: String = iter.by_ref().take(max_chars).collect();
    if iter.next().is_some() {
        format!("{collected}...")
    } else {
        collected
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn redacts_common_secret_patterns() {
        let raw = "node server.js --api-key=abc123456 --token secret999 ENV_PASSWORD=pw1 sk-1234567890123456789012345";
        let redacted = redact_cmdline(raw);
        assert!(!redacted.contains("abc123456"));
        assert!(!redacted.contains("secret999"));
        assert!(!redacted.contains("pw1"));
        assert!(!redacted.contains("sk-123456789"));
        assert!(redacted.contains("--api-key=[REDACTED]"));
        assert!(redacted.contains("--token [REDACTED]"));
        assert!(redacted.contains("ENV_PASSWORD=[REDACTED]"));
    }

    #[test]
    fn preserves_normal_flags() {
        let raw = r#"node "D:\Sample projects\app\vite.js" --port 5173 --host 127.0.0.1"#;
        assert_eq!(redact_cmdline(raw), raw);
    }
}
