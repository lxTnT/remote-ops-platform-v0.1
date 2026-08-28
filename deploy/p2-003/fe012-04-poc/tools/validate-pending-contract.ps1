function Read-StrictLfUtf8([string]$Path, [string]$Label) {
    $bytes = [IO.File]::ReadAllBytes($Path)
    if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
        throw "UTF-8 BOM is forbidden: $Label"
    }
    if ($bytes -contains [byte]13) { throw "CRLF/CR is forbidden: $Label" }
    if ($bytes.Length -eq 0 -or $bytes[$bytes.Length - 1] -ne 10) {
        throw "final LF is missing: $Label"
    }
    $utf8 = New-Object Text.UTF8Encoding($false, $true)
    try { return $utf8.GetString($bytes) }
    catch { throw "invalid UTF-8: $Label" }
}

function Assert-PendingCompanyContract(
    [string]$StatusPath,
    [string]$TemplatePath,
    [string]$SourceCommit
) {
    if ($SourceCommit -notmatch '^[0-9a-fA-F]{40}$') {
        throw 'SOURCE-COMMIT.txt is not a full SHA'
    }
    $status = Read-StrictLfUtf8 $StatusPath 'POC-STATUS.txt'
    $expectedStatus = "POC ONLY / NON-DELIVERY / SOURCE-COMMIT=$SourceCommit / COMPANY=PENDING`n"
    if ($status -cne $expectedStatus) {
        throw 'POC-STATUS.txt must be exactly NON-DELIVERY and COMPANY=PENDING'
    }

    $template = Read-StrictLfUtf8 $TemplatePath 'templates/POC-12-FIELDS.template.md'
    $companyFields = @(
        'POC_PACKAGE_OR_SOURCE_MATCH', 'DYNAMIC_LEASE_POLICY', 'WINDOWS_VIRTUAL_DRIVE',
        'UPLOAD_EVENT_ACCURATE', 'DOWNLOAD_EVENT_ACCURATE', 'DIRECTION_BLOCKING',
        'CONCURRENCY_LIMIT', 'GLOBAL_CANCEL', 'AUDIT_FAIL_CLOSED',
        'LEASE_DIRECTORY_ISOLATION', 'CLEANUP_WITHOUT_RDP_BREAK', 'POC_RESULT'
    )
    foreach ($field in $companyFields) {
        $matches = [regex]::Matches(
            $template,
            "(?m)^$([regex]::Escape($field))=(PASS|FAIL|PENDING)$"
        )
        if ($matches.Count -ne 1 -or $matches[0].Groups[1].Value -cne 'PENDING') {
            throw "company field must occur exactly once as PENDING: $field"
        }
    }
}
