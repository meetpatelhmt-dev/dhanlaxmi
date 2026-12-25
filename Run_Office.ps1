$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$path=Join-Path $env:LOCALAPPDATA 'DhanlaxmiOffice\pairing.json'
if(Test-Path -LiteralPath $path){
 $p=Get-Content -LiteralPath $path -Raw |ConvertFrom-Json
 $env:DHANLAXMI_COMPANY=$p.company
 $env:DHANLAXMI_PORT=$p.port
 $key=ConvertTo-SecureString $p.key
 $env:DHANLAXMI_PAIR=([System.Net.NetworkCredential]::new('office',$key)).Password
}
try {
 if(Test-Path -LiteralPath '..\test_data\runtime\python.exe'){
  & '..\test_data\runtime\python.exe' -I -B office_launch.py
 }else{
  & py -3 -I -B office_launch.py
 }
}finally{
 Remove-Item Env:DHANLAXMI_PAIR -ErrorAction SilentlyContinue
}
