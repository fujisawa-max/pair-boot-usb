# Requires Windows PowerShell 5.1 and a locally installed OpenSSL 3.
function Read-GatewayCandidates([string[]]$Paths) {
    $ids = @{}
    $names = @{}
    foreach ($path in $Paths) {
        $file = Get-Item -LiteralPath $path
        if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $file.Length -gt 1MB) {
            throw 'Select ordinary Windows inventory JSON files up to 1 MiB.'
        }
        $record = [IO.File]::ReadAllText($file.FullName) | ConvertFrom-Json
        $name = [string]$record.windows_computer_name
        $id = [Guid]::Empty
        $standard = $record.PSObject.Properties['kind'] -and $record.kind -ceq 'windows-standard-candidate'
        $storage = if ($standard) {
            $record.PSObject.Properties['filesystem'] -and $record.filesystem -ceq 'NTFS'
        } else {
            $record.PSObject.Properties['ntfs_uuid']
        }
        if ($record.schema -ne 1 -or
            ($record.PSObject.Properties['kind'] -and $record.kind -cne 'windows-standard-candidate') -or
            -not $record.PSObject.Properties['storage_directory'] -or -not $storage -or
            -not [Guid]::TryParse([string]$record.hardware_uuid, [ref]$id) -or
            $id -eq [Guid]::Empty -or $id.ToString() -eq 'ffffffff-ffff-ffff-ffff-ffffffffffff' -or
            $name -notmatch '\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\z' -or
            $name -match '\A(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])\z') {
            throw "Invalid Windows inventory: $($file.Name)"
        }
        if ($ids.ContainsKey($id) -or $names.ContainsKey($name)) { throw "Duplicate PC or node name: $name" }
        $ids[$id] = $true
        $names[$name] = $true
        $name
    }
}

function Invoke-GatewayOpenSsl([string]$Executable, [string]$Folder, [string[]]$Arguments, [string]$Password = '') {
    # All arguments are generated relative filenames or prevalidated ASCII values.
    if ($Arguments | Where-Object { $_ -notmatch '\A[A-Za-z0-9/._:=,+-]+\z' }) { throw 'Invalid OpenSSL argument.' }
    $start = [Diagnostics.ProcessStartInfo]::new($Executable, ($Arguments -join ' '))
    $start.WorkingDirectory = $Folder
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $start.RedirectStandardInput = $true
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $process = [Diagnostics.Process]::Start($start)
    try {
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if ($Password) {
            $bytes = [Text.Encoding]::UTF8.GetBytes($Password + "`n")
            try { $process.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length) }
            finally { [Array]::Clear($bytes, 0, $bytes.Length) }
        }
        $process.StandardInput.Close()
        if (-not $process.WaitForExit(60000)) { $process.Kill(); throw 'OpenSSL timed out.' }
        if ($process.ExitCode -ne 0) { throw "OpenSSL failed ($($Arguments[0])). Verify the CA files, passphrase and certificate validity." }
        [void]$stdout.GetAwaiter().GetResult()
        [void]$stderr.GetAwaiter().GetResult()
    } finally { $process.Dispose() }
}

function New-WindowsGatewayCredentials {
    param([string]$OpenSsl, [string]$Parent, [string]$DnsName, [string[]]$Nodes,
          [int]$Days, [int]$Count, [long]$ExpiresAt, [string]$Password, [string[]]$Existing = @())
    if ($DnsName.Length -gt 253 -or $DnsName -cnotmatch '\A([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?\z' -or
        $Days -lt 1 -or $Days -gt 364 -or $Count -lt 1 -or $Count -gt 1000 -or -not $Nodes -or
        -not $Password -or $Password.Contains("`n") -or $Password.Contains("`r")) { throw 'Invalid gateway settings.' }
    $parentItem = Get-Item -LiteralPath $Parent
    if (-not $parentItem.PSIsContainer -or ([IO.DriveInfo]::new($parentItem.Root.FullName)).DriveFormat -ne 'NTFS') { throw 'Choose a local NTFS folder.' }
    for ($ancestor = $parentItem; $null -ne $ancestor; $ancestor = $ancestor.Parent) {
        if ($ancestor.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'The output path contains a link.' }
    }
    $target = Join-Path $parentItem.FullName 'pair-gateway-credentials'
    if (Test-Path -LiteralPath $target) { throw 'The destination already exists. Choose another parent folder.' }
    $stage = Join-Path $parentItem.FullName ('.pair-gateway-' + [Guid]::NewGuid().ToString('N'))
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($identity, 'FullControl',
        'ContainerInherit,ObjectInherit', 'None', 'Allow'))
    [void][IO.Directory]::CreateDirectory($stage, $acl)
    try {
        $utf8 = [Text.UTF8Encoding]::new($false)
        if ($Existing.Count) {
            foreach ($pair in @(@{Name='ca.pem';Path=$Existing[0]}, @{Name='ca-signing.key.pem';Path=$Existing[1]}, @{Name='token.json';Path=$Existing[2]})) {
                $item = Get-Item -LiteralPath $pair.Path
                if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -gt 1MB) { throw 'Invalid existing CA or token file.' }
                if ($pair.Name -eq 'ca-signing.key.pem' -and [IO.File]::ReadAllText($item.FullName) -notmatch '\A-----BEGIN ENCRYPTED PRIVATE KEY-----') {
                    throw 'Select the encrypted CA private key.'
                }
                [IO.File]::Copy($item.FullName, (Join-Path $stage $pair.Name))
            }
        } else {
            Invoke-GatewayOpenSsl $OpenSsl $stage @('genpkey','-algorithm','RSA','-pkeyopt','rsa_keygen_bits:3072','-aes-256-cbc','-pass','stdin','-out','ca-signing.key.pem') $Password
            Invoke-GatewayOpenSsl $OpenSsl $stage @('req','-new','-x509','-sha256','-days','365','-key','ca-signing.key.pem','-passin','stdin','-out','ca.pem','-subj','/CN=PAIR-Gateway-CA','-addext','basicConstraints=critical,CA:TRUE,pathlen:0','-addext','keyUsage=critical,keyCertSign,cRLSign','-addext','subjectKeyIdentifier=hash') $Password
            $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
            $sha = [Security.Cryptography.SHA256]::Create()
            try {
                $tokens = @(for ($i = 1; $i -le $Count; $i++) {
                    $raw = [byte[]]::new(32)
                    $rng.GetBytes($raw)
                    $token = [Convert]::ToBase64String($raw).TrimEnd('=').Replace('+','-').Replace('/','_')
                    [IO.File]::WriteAllText((Join-Path $stage ('token-{0:D3}.txt' -f $i)), $token + "`n", $utf8)
                    @{sha256=([BitConverter]::ToString($sha.ComputeHash($utf8.GetBytes($token))).Replace('-','').ToLowerInvariant());expires_at=$ExpiresAt}
                })
            } finally { $sha.Dispose(); $rng.Dispose() }
            [IO.File]::WriteAllText((Join-Path $stage 'token.json'), (@{tokens=$tokens} | ConvertTo-Json -Depth 4), $utf8)
        }
        $metadata = [IO.File]::ReadAllText((Join-Path $stage 'token.json')) | ConvertFrom-Json
        $entries = if ($metadata.PSObject.Properties['tokens']) { $metadata.tokens } else { $metadata }
        if ($metadata.PSObject.Properties['tokens'] -and
            (@($metadata.PSObject.Properties).Count -ne 1 -or $metadata.tokens -isnot [array])) {
            throw 'Invalid token metadata.'
        }
        $hashes = @{}
        $latest = 0
        $now = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
        foreach ($entry in $entries) {
            if (@($entry.PSObject.Properties).Count -ne 2 -or [string]$entry.sha256 -cnotmatch '\A[0-9a-f]{64}\z' -or
                ($entry.expires_at -isnot [int] -and $entry.expires_at -isnot [long]) -or
                $entry.expires_at -lt 1 -or $hashes.ContainsKey($entry.sha256)) {
                throw 'Token metadata contains an invalid or duplicate token.'
            }
            $hashes[$entry.sha256] = $true
            $latest = [Math]::Max([long]$latest, [long]$entry.expires_at)
        }
        if ($hashes.Count -lt 1 -or $hashes.Count -gt 1000) { throw 'Invalid token count.' }
        if ($latest -le $now) { throw 'All tokens have expired.' }
        Invoke-GatewayOpenSsl $OpenSsl $stage @('x509','-in','ca.pem','-noout','-checkend',([string]($Days * 86400 + 60)))
        [IO.File]::WriteAllLines((Join-Path $stage 'tls.cnf'), [string[]]@(
            'basicConstraints=critical,CA:FALSE', 'keyUsage=critical,digitalSignature,keyEncipherment',
            'extendedKeyUsage=serverAuth', 'subjectKeyIdentifier=hash',
            'authorityKeyIdentifier=keyid:always', "subjectAltName=DNS:$DnsName"), $utf8)
        foreach ($name in $Nodes) {
            if ($name -notmatch '\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\z') { throw 'Invalid node name.' }
            $node = "nodes/$name"
            [void][IO.Directory]::CreateDirectory((Join-Path $stage $node))
            Invoke-GatewayOpenSsl $OpenSsl $stage @('req','-new','-newkey','rsa:2048','-noenc','-sha256','-subj',"/CN=$DnsName",'-keyout',"$node/key.pem",'-out','node.csr')
            Invoke-GatewayOpenSsl $OpenSsl $stage @('x509','-req','-in','node.csr','-CA','ca.pem','-CAkey','ca-signing.key.pem','-passin','stdin','-set_serial',('0x01'+[Guid]::NewGuid().ToString('N')),'-sha256','-days',"$Days",'-extfile','tls.cnf','-out',"$node/fullchain.pem") $Password
            Invoke-GatewayOpenSsl $OpenSsl $stage @('verify','-x509_strict','-CAfile','ca.pem','-no-CApath','-no-CAstore','-purpose','sslserver','-verify_hostname',$DnsName,"$node/fullchain.pem")
            foreach ($file in 'ca.pem','token.json') { [IO.File]::Copy((Join-Path $stage $file), (Join-Path $stage "$node/$file")) }
        }
        foreach ($file in 'node.csr','tls.cnf') { [IO.File]::Delete((Join-Path $stage $file)) }
        if ($Existing.Count) { [IO.File]::Delete((Join-Path $stage 'ca-signing.key.pem')) }
        [IO.Directory]::Move($stage, $target)
        $target
    } finally {
        if ([IO.Directory]::Exists($stage)) { [IO.Directory]::Delete($stage, $true) }
    }
}

function Show-GatewayCredentialDialog($Owner, [string]$Language) {
    $openssl = Get-Command openssl.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $openssl) { throw 'OpenSSL 3 (openssl.exe) must be installed and available on PATH.' }
    $picker = [Windows.Forms.OpenFileDialog]::new()
    $picker.Filter = 'JSON (*.json)|*.json'
    $picker.Multiselect = $true
    $picker.Title = 'Windows inventory JSON / Windows収集ファイル'
    try {
        if ($picker.ShowDialog($Owner) -ne 'OK') { return }
        $nodes = @(Read-GatewayCandidates $picker.FileNames)
    } finally { $picker.Dispose() }

    $dialog = [Windows.Forms.Form]::new()
    $dialog.Text = 'PAIR Gateway / PAIRゲートウェイ'
    $dialog.ClientSize = [Drawing.Size]::new(650, 345)
    $dialog.StartPosition = 'CenterParent'
    $layout = [Windows.Forms.TableLayoutPanel]::new()
    $layout.Dock = 'Fill'
    $layout.ColumnCount = 2
    $layout.AutoScroll = $true
    $dialog.Controls.Add($layout)
    $ja = $Language -eq 'ja'
    function Add-GatewayField($Label, $Control) {
        $caption = [Windows.Forms.Label]::new()
        $caption.Text = $Label
        $caption.AutoSize = $true
        $Control.Width = 385
        $row = [int]($layout.Controls.Count / 2)
        $layout.Controls.Add($caption, 0, $row)
        $layout.Controls.Add($Control, 1, $row)
    }
    $nodeList = [Windows.Forms.TextBox]::new()
    $nodeList.ReadOnly = $true
    $nodeList.Multiline = $true
    $nodeList.ScrollBars = 'Vertical'
    $nodeList.Height = 55
    $nodeList.Lines = [string[]]$nodes
    Add-GatewayField $(if ($ja) {'対象ノード'} else {'Selected nodes'}) $nodeList
    $dns = [Windows.Forms.TextBox]::new()
    Add-GatewayField $(if ($ja) {'共通DNS名'} else {'Shared DNS name'}) $dns
    $mode = [Windows.Forms.CheckBox]::new()
    $mode.Text = if ($ja) {'既存CAとtoken.jsonを使用'} else {'Reuse an existing CA and token.json'}
    Add-GatewayField $(if ($ja) {'発行方法'} else {'Issuance mode'}) $mode
    $count = [Windows.Forms.NumericUpDown]::new()
    $count.Minimum = 1; $count.Maximum = 1000; $count.Value = 30
    Add-GatewayField $(if ($ja) {'トークン件数'} else {'Token count'}) $count
    $expiry = [Windows.Forms.TextBox]::new()
    $expiry.Text = '+7'
    Add-GatewayField $(if ($ja) {'トークン期限 (YYYY-MM-DD / +日数)'} else {'Token expiry (YYYY-MM-DD / +days)'}) $expiry
    $days = [Windows.Forms.NumericUpDown]::new()
    $days.Minimum = 1; $days.Maximum = 364; $days.Value = 30
    Add-GatewayField $(if ($ja) {'ノード証明書の有効日数'} else {'Node certificate validity in days'}) $days
    $password = [Windows.Forms.TextBox]::new()
    $password.UseSystemPasswordChar = $true
    Add-GatewayField $(if ($ja) {'CA鍵のパスフレーズ'} else {'CA key passphrase'}) $password
    $repeat = [Windows.Forms.TextBox]::new()
    $repeat.UseSystemPasswordChar = $true
    Add-GatewayField $(if ($ja) {'パスフレーズ確認（新規CA）'} else {'Confirm passphrase (new CA)'}) $repeat
    $mode.Add_CheckedChanged({ $count.Enabled = $expiry.Enabled = $repeat.Enabled = -not $mode.Checked })
    $ok = [Windows.Forms.Button]::new()
    $ok.Text = if ($ja) {'保存先を選ぶ'} else {'Choose destination'}
    $ok.DialogResult = 'OK'
    Add-GatewayField '' $ok
    try {
        if ($dialog.ShowDialog($Owner) -ne 'OK') { return }
        $secret = $password.Text
        $password.Clear()
        $existing = @()
        $expiresAt = 0
        if ($mode.Checked) {
            $source = [Windows.Forms.OpenFileDialog]::new()
            try {
                foreach ($name in 'ca.pem','ca-signing.key.pem','token.json') {
                    $source.Title = $name
                    $source.FileName = $name
                    if ($source.ShowDialog($Owner) -ne 'OK') { return }
                    $existing += $source.FileName
                }
            } finally { $source.Dispose() }
        } else {
            if ($secret -cne $repeat.Text) { throw 'CA passphrases do not match.' }
            $zone = [TimeZoneInfo]::FindSystemTimeZoneById('Tokyo Standard Time')
            $today = [TimeZoneInfo]::ConvertTimeFromUtc([datetime]::UtcNow, $zone).Date
            if ($expiry.Text -match '^\+([1-9][0-9]{0,3})$' -and [int]$Matches[1] -le 3650) {
                $end = $today.AddDays([int]$Matches[1])
            } else {
                $end = [datetime]::ParseExact($expiry.Text, 'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
                if ($end -lt $today) { throw 'Token expiry must be today or later.' }
            }
            $expiresAt = ([DateTimeOffset]::new($end.AddDays(1), [TimeSpan]::FromHours(9))).ToUnixTimeSeconds()
        }
        $folder = [Windows.Forms.FolderBrowserDialog]::new()
        try {
            $folder.Description = 'Local NTFS folder / 管理者用のローカルNTFSフォルダ'
            if ($folder.ShowDialog($Owner) -ne 'OK') { return }
            $Owner.UseWaitCursor = $true
            New-WindowsGatewayCredentials -OpenSsl $openssl.Source -Parent $folder.SelectedPath -DnsName $dns.Text.Trim() -Nodes $nodes -Days $days.Value -Count $count.Value -ExpiresAt $expiresAt -Password $secret -Existing $existing
        } finally { $Owner.UseWaitCursor = $false; $folder.Dispose() }
    } finally { $dialog.Dispose() }
}
