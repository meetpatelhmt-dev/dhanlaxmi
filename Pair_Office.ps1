$ErrorActionPreference='Stop'
$folder=Join-Path $env:LOCALAPPDATA 'DhanlaxmiOffice'
$path=Join-Path $folder 'pairing.json'
if(Test-Path -LiteralPath $path){throw 'Already paired. Contact Admin before changing this registration.'}
$company=Read-Host 'Verified company GUID from migration check'
if($company -notmatch '^[0-9a-fA-F-]{36}$'){throw 'Invalid company GUID'}
$port=Read-Host 'Tally port (press Enter for 9000)'
if(!$port){$port='9000'}
if($port -notmatch '^\d{4,5}$' -or [int]$port -lt 1024 -or [int]$port -gt 65535){throw 'Invalid port'}
$key=Read-Host 'Enter the deployment pairing key' -AsSecureString
if($key.Length -lt 40){throw 'Pairing key too short'}
New-Item -ItemType Directory -Path $folder -Force | Out-Null
@{company=$company;port=$port;key=($key|ConvertFrom-SecureString)}|ConvertTo-Json|Set-Content -LiteralPath $path -Encoding ASCII
Write-Host 'Pairing settings saved for your Windows account. Run Open_Connector.bat to verify.'
