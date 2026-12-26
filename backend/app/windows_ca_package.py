"""In-memory Windows trust package for the verified browser entry point."""

import hashlib
import io
import ipaddress
import ssl
import zipfile

_INSTALL = r"""@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "REMOTEOPS_CA_DIR=%~dp0"
set "REMOTEOPS_CHECK_ONLY=0"
if /i "%~1"=="/check" set "REMOTEOPS_CHECK_ONLY=1"
"%SystemRoot%\System32\chcp.com" 65001 >nul
if errorlevel 1 goto failed
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoLogo -NoProfile -Command ^
  "$ErrorActionPreference='Stop';" ^
  "$expected='@FINGERPRINT@';" ^
  "$path=[IO.Path]::Combine($env:REMOTEOPS_CA_DIR,'data','RemoteOps-Internal-CA.cer');" ^
  "if(-not [IO.File]::Exists($path)){" ^
  "Write-Host '未找到证书，请先将 ZIP 全部解压，再运行安装证书。'; exit 2 };" ^
  "$raw=[IO.File]::ReadAllBytes($path);" ^
  "function Fingerprint([byte[]]$data){ $hash=[Security.Cryptography.SHA256]::Create();" ^
  "try{ [BitConverter]::ToString($hash.ComputeHash($data)).Replace('-','') }" ^
  "finally{ $hash.Dispose() } };" ^
  "if((Fingerprint $raw) -ne $expected){" ^
  "Write-Host '证书指纹不一致，已停止。请向管理员索取原包。'; exit 3 };" ^
  "$cert=[Security.Cryptography.X509Certificates.X509Certificate2]::new($raw);" ^
  "if($cert.HasPrivateKey -or $cert.NotBefore -gt [DateTime]::Now" ^
  "-or $cert.NotAfter -le [DateTime]::Now){" ^
  "Write-Host '证书无效，请核对系统时间并联系管理员。'; exit 4 };" ^
  "Write-Host $cert.Subject 'SHA-256' $expected;" ^
  "Write-Host 'Windows 确认窗口中的 SHA-1 指纹' $cert.Thumbprint;" ^
  "function InStore($name,$location){" ^
  "$reader=[Security.Cryptography.X509Certificates.X509Store]::new($name,$location);" ^
  "try { $reader.Open('ReadOnly,OpenExistingOnly');" ^
  "foreach($item in $reader.Certificates.Find('FindByThumbprint',$cert.Thumbprint,$false)){" ^
  "if((Fingerprint $item.RawData) -eq $expected){ return $true } }; return $false" ^
  "} finally { $reader.Close() } };" ^
  "function Trusted { (InStore 'Root' 'CurrentUser') -or (InStore 'Root' 'LocalMachine') };" ^
  "if((InStore 'Disallowed' 'CurrentUser') -or (InStore 'Disallowed' 'LocalMachine')){" ^
  "Write-Host '系统已禁止信任此证书，请联系 IT。'; exit 5 };" ^
  "if(Trusted){ Write-Host '受信任的根证书中已有此证书，跳过安装。' } else {" ^
  "if(InStore 'CA' 'CurrentUser'){ Write-Host '证书在中间证书库中，尚未被信任。' }" ^
  "else { Write-Host '当前 Windows 用户尚未信任此根证书。' };" ^
  "if($env:REMOTEOPS_CHECK_ONLY -eq '1'){ exit 6 };" ^
  "Write-Host '此操作会让当前 Windows 用户信任该 CA 签发的证书。请先核对管理员提供的指纹。';" ^
  "if((Read-Host '确认安装请输入 Y 并回车，其他输入取消') -ne 'Y'){" ^
  "Write-Host '已取消安装。'; exit 7 };" ^
  "$store=[Security.Cryptography.X509Certificates.X509Store]::new('Root','CurrentUser');" ^
  "try { $store.Open('ReadWrite'); $store.Add($cert) }" ^
  "catch { Write-Host '安装未完成。若公司策略限制安装，请联系 IT。'; exit 8 }" ^
  "finally { $store.Close() };" ^
  "if(-not (Trusted)){ Write-Host '未在受信任的根证书中找到此证书，请联系管理员。'; exit 9 };" ^
  "Write-Host '已安装到当前用户的受信任根证书库。' };" ^
  "try { $request=[Net.HttpWebRequest]::Create('https://@HOST@/api/health');" ^
  "$request.Timeout=7000; $request.AllowAutoRedirect=$false; $request.Proxy=$null;" ^
  "$response=$request.GetResponse();" ^
  "try { if([int]$response.StatusCode -ne 200){ throw 'HTTP' } }" ^
  "finally { $response.Close() } } catch {" ^
  "Write-Host '已找到根证书，但平台连接检查未通过。请检查公司网络、时间和证书策略。';" ^
  "Write-Host '无需反复安装。'; exit 10 };" ^
  "Write-Host '根证书和平台 HTTPS 检查均通过。请完全退出 Chrome，重新打开 https://@HOST@'; exit 0"
set "result=%errorlevel%"
if "%result%"=="1" goto failed
if "%result%"=="9009" goto failed
goto finish
:failed
echo Unable to run the certificate check. Please contact IT.
set "result=1"
:finish
if "%REMOTEOPS_CHECK_ONLY%"=="0" pause
exit /b %result%
"""

_GUIDE = r"""RemoteOps 内部 HTTPS 根证书 · Windows

1. 从公司可信渠道获取安装包。右键 ZIP 选择“全部解压”，保留 data 文件夹。
2. 使用日常打开 Chrome 的 Windows 账号双击“安装证书.cmd”。
3. 这将使当前用户信任该根证书签发的证书。请对照管理员另行提供的 SHA-256 指纹。
   一致时输入 Y 并回车。如有 Windows 安全提示，核对名称和脚本显示的 SHA-1 指纹后确认。
4. 两项检查通过后，完全退出 Chrome，重新打开 https://@HOST@ 并确认没有证书警告。

脚本只安装公开根证书，无需输入账号密码。若公司策略限制安装，请联系 IT。
再次运行会跳过已信任的证书。连接检查失败时请核对公司网络、系统时间和平台状态。
仅检查时，在解压目录中打开 PowerShell，运行 .\安装证书.cmd /check

如需移除，打开 certmgr.msc → 受信任的根证书颁发机构 → 证书。
按名称和指纹核对，只移除自己导入的该枚证书。移除后浏览器可能重新出现警告。
"""


def windows_ca_package(host: str, pem: str, fingerprint: str) -> bytes:
    address = str(ipaddress.IPv4Address(host))
    der = ssl.PEM_cert_to_DER_cert(pem)
    digest = hashlib.sha256(der).hexdigest()
    if digest != fingerprint or ssl.DER_cert_to_PEM_cert(der).strip() != pem.strip():
        raise ValueError("Unexpected certificate")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=der)
    if context.get_ca_certs(binary_form=True) != [der]:
        raise ValueError("Expected a single CA")
    script = _INSTALL.replace("@HOST@", address).replace("@FINGERPRINT@", digest.upper())
    guide = _GUIDE.replace("@HOST@", address)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as package:
        package.writestr("安装证书.cmd", script.replace("\n", "\r\n").encode("utf-8"))
        package.writestr("使用说明.txt", guide.replace("\n", "\r\n").encode("utf-8-sig"))
        package.writestr("data/RemoteOps-Internal-CA.cer", der)
    return buffer.getvalue()
