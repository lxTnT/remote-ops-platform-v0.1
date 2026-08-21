[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

function Read-Repo([string]$Path) {
    $resolved = Join-Path $repo $Path
    if (-not (Test-Path -LiteralPath $resolved -PathType Leaf)) {
        throw "missing FE-009B contract file: $Path"
    }
    return [IO.File]::ReadAllText($resolved)
}

function Require([string]$Text, [string]$Pattern, [string]$Reason) {
    if ($Text -notmatch $Pattern) { throw "FE-009B contract missing: $Reason" }
}

function Forbid([string]$Text, [string]$Pattern, [string]$Reason) {
    if ($Text -match $Pattern) { throw "FE-009B legacy contract remains: $Reason" }
}

$envExample = Read-Repo 'deploy/p2-003/.env.example'
$bind = Read-Repo 'deploy/p2-003/scripts/bind-extension-jar.sh'
$jarValidation = Read-Repo 'deploy/p2-003/scripts/validate-extension-jar.sh'
$preflight = Read-Repo 'deploy/p2-003/scripts/ubuntu-preflight.sh'
$validate = Read-Repo 'deploy/p2-003/scripts/ubuntu-validate.sh'
$deploy = Read-Repo 'deploy/p2-003/scripts/ubuntu-deploy.sh'
$rollback = Read-Repo 'deploy/p2-003/scripts/rollback.sh'
$builder = Read-Repo 'tools/build-p2-003-package.ps1'
$packageValidator = Read-Repo 'tools/validate-delivery-package.ps1'
$validatorTest = Read-Repo 'tools/test-fe009-validator.ps1'
$packageTest = Read-Repo 'tools/test-fe009-package-ps51.ps1'
$jarBehaviorTest = Read-Repo 'tools/test-fe009b-jar.ps1'
$poolUi = Read-Repo 'frontend/src/components/WorkspaceResources.vue'
$poolInstanceLabel = ([char]0x6c60) + ([char]0x5185) + ([char]0x5b9e) + ([char]0x4f8b)
$reusableInstanceLabel = ([char]0x53ef) + ([char]0x590d) + ([char]0x7528) + ([char]0x5b9e) + ([char]0x4f8b)
$ambiguousMemberLabel = ([char]0x6210) + ([char]0x5458)

Require $envExample 'GUACAMOLE_EXTENSION_JAR_HOST_PATH=\.\./\.\./extensions/remote-ops-guacamole\.jar' 'current package-relative JAR template'
Forbid $envExample '/etc/remote-ops/p2-003/extensions/remote-ops-guacamole\.jar' 'shared host JAR path'

foreach ($contract in @($bind, $jarValidation)) {
    Require $contract 'realpath' 'realpath boundary check'
    Require $contract 'extensions/remote-ops-guacamole\.jar' 'current package extension path'
    Require $contract 'remote-ops-guacamole\.jar\.sha256' 'JAR sidecar check'
    Require $contract 'MANIFEST-SHA256\.txt' 'package Manifest check'
    Require $contract 'sha256sum' 'JAR SHA-256 check'
    Forbid $contract 'rm -rf|rm -r|find .* -delete' 'recursive deletion'
}
Require $bind 'GUACAMOLE_EXTENSION_JAR_HOST_PATH' 'controlled .env binding key'
Require $bind 'GUACAMOLE_EXTENSION_JAR_HOST_PATH=' 'controlled .env rewrite'
Forbid $bind 'cat .*\.env|printf .*\.env|echo .*\.env' 'printing .env contents'

Require $preflight 'validate-extension-jar\.sh' 'preflight package JAR validation'
Require $validate 'validate-extension-jar\.sh' 'runtime validate package JAR validation'
Require $deploy 'bind-extension-jar' 'controlled bind command entry point'
Require $deploy 'bind-extension-jar\.sh' 'controlled bind script dispatch'

Require $rollback 'down --remove-orphans' 'stop current package before rollback'
Require $rollback 'previous|approved|PACKAGE_DIR|ROLLBACK' 'explicit previous-package rollback boundary'
Require $rollback 'bind-extension-jar\.sh' 'previous package JAR bind during rollback'
Require $rollback 'PREVIOUS_PACKAGE_APPROVED' 'explicit rollback approval boundary'
Require $rollback 'PREVIOUS_PACKAGE_MANIFEST_SHA256' 'approved previous Manifest binding'
Require $rollback 'bash "\$current_binder" --legacy-r2 "\$previous_package_dir"' 'current controlled binder targets approved legacy r2'
Require $rollback 'previous_parent_dir.*current_parent_dir' 'rollback package family path boundary'
Require $rollback 'sha256sum' 'rollback JAR and Manifest hash validation'
Require $rollback 'LEGACY_R2_SOURCE_COMMIT' 'rollback fixed legacy r2 source identity preflight'
Require $rollback 'SOURCE-COMMIT\.txt' 'rollback source commit preflight'
Require $rollback 'deploy|status|validate' 'previous package validation sequence'
Forbid $rollback 'find .*\.\./|ls .*\.\./|sort .*version|tail -n 1' 'guessing previous package directory'
Forbid $rollback 'down .*--volumes|volume.*delete|rm -rf|rm -r' 'deleting runtime state or package history'

Require $builder 'FE-009 package version must be 0\.7\.0-r3' 'FE-009B r3 builder version'
Require $builder 'Package-Version: 0\.7\.0-r3' 'FE-009B r3 package metadata'
Require $packageValidator 'FE-009 package version must be 0\.7\.0-r3' 'FE-009B r3 validator version'
Require $packageValidator 'extensions/remote-ops-guacamole\.jar' 'package-relative JAR entry validation'
Require $packageTest "\$version = '0\.7\.0-r3'" 'PS5.1 r3 package fixture'
Require $validatorTest '0\.7\.0-r3' 'validator r3 fixture'
Require $jarBehaviorTest 'r3.*r2.*r3' 'temporary version-isolation sequence'
Require $jarBehaviorTest 'legacy-r2|legacy r2 rollback' 'legacy r2 rollback fixture'
Require $jarBehaviorTest 'rollback.*order|bind-verified' 'rollback orchestration order assertion'
Require $jarBehaviorTest 'PREVIOUS_PACKAGE_APPROVED|incomplete|escape' 'rollback negative fixtures'
Require $jarBehaviorTest 'direct arbitrary package argument rejected' 'direct arbitrary binder target negative'
Require $jarBehaviorTest 'wrong legacy source commit rejected' 'legacy source commit identity negative'
Require $jarBehaviorTest 'rollback wrong legacy source rejected before stop' 'rollback wrong source preflight negative'
Require $jarBehaviorTest 'rollback missing legacy source rejected before stop' 'rollback missing source preflight negative'
Require $bind 'legacy-r2' 'narrow legacy binder mode'
Require $bind '1c7833258a9f8a0c96380de3b0ccf28e18a87c6e' 'fixed legacy r2 source identity'
Require $jarBehaviorTest 'symlink' 'symlink escape behavior test'
Require $poolUi $poolInstanceLabel 'POOL instance wording'
Require $poolUi $reusableInstanceLabel 'POOL reusable-instance wording'
Forbid $poolUi $ambiguousMemberLabel 'ambiguous POOL member wording'

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: FE-009B current-package JAR realpath/SHA/bind/preflight/validate/rollback contract'
