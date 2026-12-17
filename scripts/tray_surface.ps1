# Windows ARM64 System-Tray Surface (System.Windows.Forms.NotifyIcon) for human-ai-layer
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\tray_surface.ps1 [-DaemonUrl http://127.0.0.1:8787] [-DryRun]

param(
    [string]$DaemonUrl = "http://127.0.0.1:8787",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$parsedUri = $null
if (-not [Uri]::TryCreate($DaemonUrl, [UriKind]::Absolute, [ref]$parsedUri)) {
    throw "Invalid DaemonUrl: $DaemonUrl"
}
if ($parsedUri.Scheme -notin @("http", "https")) {
    throw "HTTP/HTTPS DaemonUrl required (got $($parsedUri.Scheme))."
}
if ($parsedUri.Host -notin @("127.0.0.1", "localhost", "::1")) {
    throw "Loopback-only DaemonUrl required (got $($parsedUri.Host))."
}
$baseUrl = $DaemonUrl.TrimEnd("/")

if ($DryRun) {
    @{
        status       = "dry_run_ok"
        daemon_url   = $baseUrl
        menu_actions = @("Status", "Inspect Queued Updates", "Pause/Resume Ambient Polling", "Push-to-Talk", "Quick Ask", "Quit")
    } | ConvertTo-Json -Compress
    exit 0
}

if ([System.Threading.Thread]::CurrentThread.GetApartmentState() -ne [System.Threading.ApartmentState]::STA) {
    Start-Process -FilePath "powershell.exe" -ArgumentList @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-Sta",
        "-File", $PSCommandPath, "-DaemonUrl", $baseUrl
    )
    exit 0
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

function Invoke-HalGet([string]$Route) {
    return Invoke-RestMethod -Uri "$baseUrl$Route" -Method Get -TimeoutSec 5
}

function Invoke-HalPost([string]$Route, [hashtable]$Body) {
    $json = $Body | ConvertTo-Json -Compress
    return Invoke-RestMethod -Uri "$baseUrl$Route" -Method Post -ContentType "application/json; charset=utf-8" -Body $json -TimeoutSec 15
}

function Show-QuickAskDialog {
    $form = New-Object System.Windows.Forms.Form
    $form.Text = "human-ai-layer - Quick Ask"
    $form.Size = New-Object System.Drawing.Size(440, 270)
    $form.StartPosition = "CenterScreen"
    $form.FormBorderStyle = "FixedDialog"
    $form.MaximizeBox = $false

    $promptLabel = New-Object System.Windows.Forms.Label
    $promptLabel.Text = "Intent / Prompt:"
    $promptLabel.Location = New-Object System.Drawing.Point(12, 12)
    $promptLabel.AutoSize = $true
    $form.Controls.Add($promptLabel)

    $promptBox = New-Object System.Windows.Forms.TextBox
    $promptBox.Location = New-Object System.Drawing.Point(12, 34)
    $promptBox.Size = New-Object System.Drawing.Size(400, 68)
    $promptBox.Multiline = $true
    $form.Controls.Add($promptBox)

    $channelBox = New-Object System.Windows.Forms.ComboBox
    $channelBox.Location = New-Object System.Drawing.Point(12, 112)
    $channelBox.Size = New-Object System.Drawing.Size(220, 24)
    $channelBox.DropDownStyle = [System.Windows.Forms.ComboBoxStyle]::DropDownList
    [void]$channelBox.Items.Add("Interrupt Toast (0.92)")
    [void]$channelBox.Items.Add("Ambient Toast (0.30)")
    [void]$channelBox.Items.Add("Inline Dialog (0.60)")
    $channelBox.SelectedIndex = 0
    $form.Controls.Add($channelBox)

    $localCheck = New-Object System.Windows.Forms.CheckBox
    $localCheck.Text = "Local-Only (FW-T3, never cloud)"
    $localCheck.Location = New-Object System.Drawing.Point(12, 146)
    $localCheck.AutoSize = $true
    $localCheck.Checked = $true
    $form.Controls.Add($localCheck)

    $sendBtn = New-Object System.Windows.Forms.Button
    $sendBtn.Text = "Send"
    $sendBtn.Location = New-Object System.Drawing.Point(246, 184)
    $sendBtn.DialogResult = [System.Windows.Forms.DialogResult]::OK
    $form.AcceptButton = $sendBtn
    $form.Controls.Add($sendBtn)

    $cancelBtn = New-Object System.Windows.Forms.Button
    $cancelBtn.Text = "Cancel"
    $cancelBtn.Location = New-Object System.Drawing.Point(332, 184)
    $cancelBtn.DialogResult = [System.Windows.Forms.DialogResult]::Cancel
    $form.CancelButton = $cancelBtn
    $form.Controls.Add($cancelBtn)

    if ($form.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) {
        return
    }
    $promptText = $promptBox.Text.Trim()
    if (-not $promptText) {
        return
    }
    try {
        $privacy = if ($localCheck.Checked) { "local_only" } else { "cloud_redacted" }
        $urgency = switch ($channelBox.SelectedIndex) {
            1 { 0.30 }
            2 { 0.60 }
            default { 0.92 }
        }
        $res = Invoke-HalPost "/intent" @{
            prompt  = $promptText
            surface = "tray"
            urgency = $urgency
            privacy = $privacy
        }
        [System.Windows.Forms.MessageBox]::Show(
            "[$($res.driver):$($res.model) | $($res.channel)]`n`n$($res.summary)",
            "human-ai-layer Response"
        ) | Out-Null
    } catch {
        [System.Windows.Forms.MessageBox]::Show("Daemon request failed: $($_.Exception.Message)", "human-ai-layer") | Out-Null
    }
}

$trayIcon = New-Object System.Windows.Forms.NotifyIcon
$trayIcon.Icon = [System.Drawing.SystemIcons]::Application
$trayIcon.Text = "human-ai-layer ($baseUrl)"
$trayIcon.Visible = $true

$menu = New-Object System.Windows.Forms.ContextMenuStrip

$statusItem = $menu.Items.Add("Status")
$statusItem.Add_Click({
    try {
        $h = Invoke-HalGet "/health"
        $s = Invoke-HalGet "/state"
        $msg = @(
            "Status: $($h.status) ($($h.os)/$($h.arch))"
            "Polling Paused: $($h.polling_paused)"
            "Queued Updates: $($h.queued_notifications)"
            "Rolling Summary: $($s.rolling_summary)"
        ) -join "`n"
        [System.Windows.Forms.MessageBox]::Show($msg, "human-ai-layer Status") | Out-Null
    } catch {
        [System.Windows.Forms.MessageBox]::Show("Daemon unreachable: $($_.Exception.Message)", "human-ai-layer") | Out-Null
    }
})

$queueItem = $menu.Items.Add("Inspect Queued Updates")
$queueItem.Add_Click({
    try {
        $q = Invoke-HalGet "/queue"
        if ($q.count -eq 0) {
            [System.Windows.Forms.MessageBox]::Show("No queued updates.", "human-ai-layer Queue") | Out-Null
            return
        }
        $lines = $q.items | ForEach-Object { "- [$($_.channel)] $($_.summary)" }
        $answer = [System.Windows.Forms.MessageBox]::Show(
            (($lines -join "`n") + "`n`nClear queue?"),
            "human-ai-layer Queue ($($q.count))",
            [System.Windows.Forms.MessageBoxButtons]::YesNo
        )
        if ($answer -eq [System.Windows.Forms.DialogResult]::Yes) {
            Invoke-HalPost "/queue/clear" @{} | Out-Null
        }
    } catch {
        [System.Windows.Forms.MessageBox]::Show("Queue check failed: $($_.Exception.Message)", "human-ai-layer") | Out-Null
    }
})

$pollItem = $menu.Items.Add("Pause / Resume Ambient Polling")
$pollItem.Add_Click({
    try {
        $res = Invoke-HalPost "/polling" @{ action = "toggle" }
        $state = if ($res.polling_paused) { "PAUSED" } else { "ACTIVE" }
        $trayIcon.ShowBalloonTip(2500, "human-ai-layer", "Ambient polling is now $state.", [System.Windows.Forms.ToolTipIcon]::Info)
    } catch {
        [System.Windows.Forms.MessageBox]::Show("Polling toggle failed: $($_.Exception.Message)", "human-ai-layer") | Out-Null
    }
})

$askItem = $menu.Items.Add("Quick Ask...")
$askItem.Add_Click({ Show-QuickAskDialog })

$pttItem = $menu.Items.Add("Push-to-Talk (Start / Stop)")
$pttItem.Add_Click({
    try {
        $st = Invoke-HalGet "/ptt"
        if (-not $st.ptt_active) {
            Invoke-HalPost "/ptt" @{ action = "start" } | Out-Null
            $trayIcon.ShowBalloonTip(2000, "human-ai-layer", "Push-to-Talk recording in volatile RAM...", [System.Windows.Forms.ToolTipIcon]::Info)
        } else {
            $res = Invoke-HalPost "/ptt" @{ action = "stop"; submit_intent = $true }
            $trayIcon.ShowBalloonTip(2500, "human-ai-layer", "Push-to-Talk stopped (RAM wiped).", [System.Windows.Forms.ToolTipIcon]::Info)
        }
    } catch {
        [System.Windows.Forms.MessageBox]::Show("Push-to-Talk failed: $($_.Exception.Message)", "human-ai-layer") | Out-Null
    }
})

$menu.Items.Add("-") | Out-Null

$quitItem = $menu.Items.Add("Quit")
$quitItem.Add_Click({
    $trayIcon.Visible = $false
    $trayIcon.Dispose()
    [System.Windows.Forms.Application]::Exit()
})

$trayIcon.ContextMenuStrip = $menu
[System.Windows.Forms.Application]::Run()
