[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

# Sanitized, read-only inventory. Do not add host names, addresses, users,
# product keys, domain names, routes, installed VPN software, or credentials.
$os = Get-CimInstance -ClassName Win32_OperatingSystem
$terminalServer = Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server'
$rdpTcp = Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp'
$timeService = Get-Service -Name W32Time -ErrorAction SilentlyContinue
$rdpFirewallRules = @(Get-NetFirewallRule -PolicyStore ActiveStore -ErrorAction SilentlyContinue |
    Where-Object { $_.Service -eq 'TermService' -and $_.Enabled -eq 'True' })

Write-Output 'Windows POC inventory (sanitized)'
Write-Output ("collected_at_utc={0}" -f [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ'))
Write-Output ("os_caption={0}" -f $os.Caption)
Write-Output ("os_version={0}" -f $os.Version)
Write-Output ("os_build={0}" -f $os.BuildNumber)
Write-Output ("architecture={0}" -f $os.OSArchitecture)
Write-Output ("memory_total_gib={0:N1}" -f ($os.TotalVisibleMemorySize / 1MB))
Write-Output ("rdp_enabled={0}" -f ($terminalServer.fDenyTSConnections -eq 0))
Write-Output ("nla_required={0}" -f ($rdpTcp.UserAuthentication -eq 1))
Write-Output ("rdp_enabled_firewall_rule_count={0}" -f $rdpFirewallRules.Count)
Write-Output ("windows_time_service={0}" -f $(if ($timeService) { $timeService.Status } else { 'Unavailable' }))
Write-Output ("user_language_tags={0}" -f ((Get-WinUserLanguageList | ForEach-Object LanguageTag) -join ','))

try {
    Add-Type -AssemblyName System.Windows.Forms
    $primary = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
    Write-Output ("primary_display={0}x{1}" -f $primary.Width, $primary.Height)
}
catch {
    Write-Output 'primary_display=unavailable'
}
