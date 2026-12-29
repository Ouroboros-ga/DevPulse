/// Exact executable names only. Do not inspect window captions, URLs or documents.
pub fn classify(app: Option<&str>, probe: Option<&str>) -> &'static str {
    if probe == Some("no_window") {
        return "无前台窗口";
    }
    let Some(app) = app else { return "未知" };
    match app.to_ascii_lowercase().as_str() {
        "endfield.exe"
        | "genshinimpact.exe"
        | "yuanshen.exe"
        | "starrail.exe"
        | "valorant-win64-shipping.exe"
        | "cs2.exe"
        | "league of legends.exe"
        | "minecraft.windows.exe" => "游戏",
        "code.exe"
        | "devenv.exe"
        | "idea64.exe"
        | "pycharm64.exe"
        | "webstorm64.exe"
        | "goland64.exe"
        | "clion64.exe"
        | "rider64.exe"
        | "cursor.exe"
        | "antigravity.exe"
        | "微信开发者工具.exe"
        | "windowsterminal.exe"
        | "powershell.exe"
        | "pwsh.exe"
        | "cmd.exe"
        | "datagrip64.exe" => "开发与终端",
        "chatgpt.exe" | "codex.exe" | "claude.exe" | "doubao.exe" | "gemini.exe" => "AI 助手",
        "dingtalk.exe" | "weixin.exe" | "wechat.exe" | "wxwork.exe" | "qq.exe" | "lark.exe"
        | "feishu.exe" | "teams.exe" | "ms-teams.exe" | "slack.exe" | "wps.exe" | "et.exe"
        | "wpp.exe" | "winword.exe" | "excel.exe" | "powerpnt.exe" | "outlook.exe"
        | "onenote.exe" => "办公与通信",
        "msedge.exe" | "chrome.exe" | "firefox.exe" | "brave.exe" | "opera.exe" => "浏览器",
        "jianyingpro.exe" | "capcut.exe" | "potplayermini64.exe" | "vlc.exe" | "obs64.exe" => {
            "影音与创作"
        }
        "lockapp.exe" | "logonui.exe" => "锁屏与登录",
        "explorer.exe"
        | "dwm.exe"
        | "taskmgr.exe"
        | "snippingtool.exe"
        | "shellexperiencehost.exe"
        | "startmenuexperiencehost.exe"
        | "systemsettings.exe" => "系统桌面",
        _ => "其他",
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn scene_separates_unknown_failed_and_absent() {
        assert_eq!(classify(None, Some("no_window")), "无前台窗口");
        assert_eq!(classify(None, Some("failed")), "未知");
        assert_eq!(classify(Some("EndField.EXE"), None), "游戏");
        assert_eq!(classify(Some("GameViewer.exe"), None), "其他");
        assert_eq!(classify(Some("微信开发者工具.exe"), None), "开发与终端");
        assert_eq!(classify(Some("ChatGPT.exe"), None), "AI 助手");
    }
}
