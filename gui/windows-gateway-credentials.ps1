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

function New-PairPrivateStage([string]$Parent, [string]$Name) {
    $parentItem = Get-Item -LiteralPath $Parent
    if (-not $parentItem.PSIsContainer -or ([IO.DriveInfo]::new($parentItem.Root.FullName)).DriveFormat -ne 'NTFS') { throw 'Choose a local NTFS folder.' }
    for ($ancestor = $parentItem; $null -ne $ancestor; $ancestor = $ancestor.Parent) {
        if ($ancestor.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'The output path contains a link.' }
    }
    $target = Join-Path $parentItem.FullName $Name
    if (Test-Path -LiteralPath $target) { throw 'The destination already exists. Choose another parent folder.' }
    $stage = Join-Path $parentItem.FullName ('.pair-gateway-' + [Guid]::NewGuid().ToString('N'))
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($identity, 'FullControl',
        'ContainerInherit,ObjectInherit', 'None', 'Allow'))
    [void][IO.Directory]::CreateDirectory($stage, $acl)
    @{Stage=$stage; Target=$target}
}

function Get-PairDistributionUrl([string]$Text) {
    $value = $Text.Trim()
    if ($value -cmatch '\A[a-z0-9.-]+:[0-9]{1,5}\z') { $value = "https://$value/pair" }
    if ($value -cnotmatch '\Ahttps://[a-z0-9.-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~-]+)*/?\z') {
        throw 'Enter an HTTPS distribution URL or host:port.'
    }
    $uri = [Uri]$value
    if ($uri.HostNameType -ne 'Dns' -or $uri.Host -cnotmatch '\A(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?\z' -or
        $uri.Port -lt 1 -or $value -match '/\.\.?(?:/|$)') { throw 'Invalid distribution address.' }
    $value.TrimEnd('/')
}

function Get-PairGatewayKeyDirectory([string]$Root, [string]$Cluster, [string]$Dns) {
    if ($Cluster -cnotmatch '\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\z' -or $Cluster.EndsWith('.') -or
        $Dns -cnotmatch '\A(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*\z') {
        throw 'Enter a valid cluster ID and shared DNS name.'
    }
    if ($Root -notmatch '\A(?:[A-Za-z]:[\\/]|\\\\)') { throw 'Choose an absolute PAIR-keys folder.' }
    $item = Get-Item -LiteralPath $Root -ErrorAction Stop
    if (-not $item.PSIsContainer) { throw 'Choose an existing PAIR-keys folder.' }
    $directory=$item.FullName
    foreach ($part in 'clusters',$Cluster,'gateways',$Dns) {
        $directory=Join-Path $directory $part
        if (Test-Path -LiteralPath $directory) {
            $entry=Get-Item -LiteralPath $directory -ErrorAction Stop
            if (-not $entry.PSIsContainer -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw 'PAIR-keys contains a linked or invalid directory.'
            }
        }
    }
    $directory
}

function New-WindowsGatewayCredentials {
    param([string]$OpenSsl, [string]$Parent, [string]$DnsName, [string[]]$Nodes,
          [int]$Days, [string]$Password, [string]$DistributionUrl,
          [string]$ExistingDirectory = '', [string]$DistributionCa = '',
          [string]$OutputName = 'pair-gateway-credentials')
    if ($DnsName.Length -gt 253 -or $DnsName -cnotmatch '\A([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?\z' -or
        $Days -lt 1 -or $Days -gt 364 -or -not $Nodes -or
        -not $Password -or $Password.Contains("`n") -or $Password.Contains("`r")) { throw 'Invalid gateway settings.' }
    $DistributionUrl = Get-PairDistributionUrl $DistributionUrl
    $output = New-PairPrivateStage $Parent $OutputName
    $target = $output.Target
    $stage = $output.Stage
    try {
        $utf8 = [Text.UTF8Encoding]::new($false)
        if ($ExistingDirectory) {
            foreach ($file in 'ca.pem','ca-signing.key.pem','distribution-signing-public.pem') {
                Copy-PairGatewayInput (Join-Path $ExistingDirectory $file) (Join-Path $stage $file)
            }
            if ([IO.File]::ReadAllText((Join-Path $stage 'ca-signing.key.pem')) -notmatch '\A-----BEGIN ENCRYPTED PRIVATE KEY-----') {
                throw 'Select the encrypted CA private key.'
            }
        } else {
            Invoke-GatewayOpenSsl $OpenSsl $stage @('genpkey','-algorithm','RSA','-pkeyopt','rsa_keygen_bits:3072','-aes-256-cbc','-pass','stdin','-out','ca-signing.key.pem') $Password
            Invoke-GatewayOpenSsl $OpenSsl $stage @('req','-new','-x509','-sha256','-days','365','-key','ca-signing.key.pem','-passin','stdin','-out','ca.pem','-subj','/CN=PAIR-Gateway-CA','-addext','basicConstraints=critical,CA:TRUE,pathlen:0','-addext','keyUsage=critical,keyCertSign,cRLSign','-addext','subjectKeyIdentifier=hash') $Password
            Invoke-GatewayOpenSsl $OpenSsl $stage @('genpkey','-algorithm','EC','-pkeyopt','ec_paramgen_curve:P-256','-aes-256-cbc','-pass','stdin','-out','distribution-signing-private.pem') $Password
            Invoke-GatewayOpenSsl $OpenSsl $stage @('pkey','-in','distribution-signing-private.pem','-passin','stdin','-pubout','-out','distribution-signing-public.pem') $Password
        }
        Invoke-GatewayOpenSsl $OpenSsl $stage @('x509','-in','ca.pem','-noout','-checkend',([string]($Days * 86400 + 60)))
        [IO.File]::WriteAllLines((Join-Path $stage 'tls.cnf'), [string[]]@(
            'basicConstraints=critical,CA:FALSE', 'keyUsage=critical,digitalSignature,keyEncipherment',
            'extendedKeyUsage=serverAuth', 'subjectKeyIdentifier=hash',
            'authorityKeyIdentifier=keyid:always', "subjectAltName=DNS:$DnsName"), $utf8)
        $nodeFiles = @('ca.pem','gateway-distribution.json','distribution-signing-public.pem')
        if ($DistributionCa) {
            Copy-PairGatewayInput $DistributionCa (Join-Path $stage 'distribution-ca.pem')
            $nodeFiles += 'distribution-ca.pem'
        }
        Invoke-GatewayOpenSsl $OpenSsl $stage @('pkey','-pubin','-in','distribution-signing-public.pem','-pubcheck','-noout')
        $distribution = [ordered]@{schema=1;kind='pair-gateway-distribution';dns_name=$DnsName;distribution_base_url=$DistributionUrl}
        [IO.File]::WriteAllText((Join-Path $stage 'gateway-distribution.json'), ($distribution | ConvertTo-Json), $utf8)
        foreach ($name in $Nodes) {
            if ($name -notmatch '\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\z') { throw 'Invalid node name.' }
            $node = "nodes/$name"
            [void][IO.Directory]::CreateDirectory((Join-Path $stage $node))
            Invoke-GatewayOpenSsl $OpenSsl $stage @('req','-new','-newkey','rsa:2048','-noenc','-sha256','-subj',"/CN=$DnsName",'-keyout',"$node/key.pem",'-out','node.csr')
            Invoke-GatewayOpenSsl $OpenSsl $stage @('x509','-req','-in','node.csr','-CA','ca.pem','-CAkey','ca-signing.key.pem','-passin','stdin','-set_serial',('0x01'+[Guid]::NewGuid().ToString('N')),'-sha256','-days',"$Days",'-extfile','tls.cnf','-out',"$node/fullchain.pem") $Password
            Invoke-GatewayOpenSsl $OpenSsl $stage @('verify','-x509_strict','-CAfile','ca.pem','-no-CApath','-no-CAstore','-purpose','sslserver','-verify_hostname',$DnsName,"$node/fullchain.pem")
            foreach ($file in $nodeFiles) { [IO.File]::Copy((Join-Path $stage $file), (Join-Path $stage "$node/$file")) }
        }
        foreach ($file in 'node.csr','tls.cnf') { [IO.File]::Delete((Join-Path $stage $file)) }
        if ($ExistingDirectory) { [IO.File]::Delete((Join-Path $stage 'ca-signing.key.pem')) }
        [IO.Directory]::Move($stage, $target)
        $target
    } finally {
        if ([IO.Directory]::Exists($stage)) { [IO.Directory]::Delete($stage, $true) }
    }
}

function Copy-PairGatewayInput([string]$Source,[string]$Destination) {
    $item = Get-Item -LiteralPath $Source -ErrorAction Stop
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -gt 1MB) {
        throw 'Select an ordinary file up to 1 MiB.'
    }
    [IO.File]::Copy($item.FullName, $Destination)
}

function Get-PairTokenExpiry([string]$Text) {
    $zone = [TimeZoneInfo]::FindSystemTimeZoneById('Tokyo Standard Time')
    $today = [TimeZoneInfo]::ConvertTimeFromUtc([datetime]::UtcNow, $zone).Date
    if ($Text -match '^\+([1-9][0-9]{0,3})$' -and [int]$Matches[1] -le 3650) {
        $end = $today.AddDays([int]$Matches[1])
    } else {
        $end = [datetime]::ParseExact($Text, 'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
    }
    if ($end -lt $today) { throw 'Token expiry must be today or later.' }
    ([DateTimeOffset]::new($end.AddDays(1), [TimeSpan]::FromHours(9))).ToUnixTimeSeconds()
}

function Get-PairTokenRecipients([string]$Csv, [int]$Reserve) {
    $rows = @()
    if ($Csv) {
        $file = Get-Item -LiteralPath $Csv -ErrorAction Stop
        if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $file.Length -gt 1MB) {
            throw 'Select an ordinary UTF-8 CSV up to 1 MiB.'
        }
        $rows = @(Import-Csv -LiteralPath $file.FullName -Encoding UTF8)
        if (-not $rows.Count -or -not ($rows[0].PSObject.Properties['name'] -or $rows[0].PSObject.Properties['email'])) {
            throw 'The CSV requires a name or email column and at least one row.'
        }
    }
    if ($Reserve -lt 0 -or ($rows.Count + $Reserve) -notin (1..1000)) { throw 'Select 1 to 1000 recipients and reserves in total.' }
    $used = @{}
    $emails = @{}
    $rows += @(for ($i=1; $i -le $Reserve; $i++) { [pscustomobject]@{name=('dummy-{0:D3}' -f $i);email=''} })
    foreach ($row in $rows) {
        $name = if ($row.PSObject.Properties['name']) { ([string]$row.name).Trim() } else { '' }
        $email = if ($row.PSObject.Properties['email']) { ([string]$row.email).Trim() } else { '' }
        if ((-not $name -and -not $email) -or $name.Length -gt 100 -or $email.Length -gt 150 -or
            "$name$email" -match '[\p{Cc}\p{Cf}]' -or
            ($email -and ($email -notmatch '^[^@\s]+@[^@\s]+$' -or $emails.ContainsKey($email)))) {
            throw 'Invalid recipient or duplicate email address.'
        }
        if ($email) { $emails[$email] = $true }
        $stem = if ($name) { $name } else { $email }
        $stem = ($stem -replace '[<>:"/\\|?*]', '_').TrimEnd(' ','.')
        if (-not $stem) { $stem = 'recipient' }
        if ($stem -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])\.') { $stem = '_' + $stem }
        $filename = "$stem - token.txt"
        $index = 2
        while ($used.ContainsKey($filename)) {
            $filename = "$stem ($index) - token.txt"
            $index++
        }
        $used[$filename] = $true
        [pscustomobject]@{name=$name;email=$email;filename=$filename}
    }
}

function New-PairTokens([string]$Parent, [object[]]$Recipients, [long]$ExpiresAt) {
    $output = New-PairPrivateStage $Parent 'pair-gateway-tokens'
    $stage = $output.Stage
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    $sha = [Security.Cryptography.SHA256]::Create()
    $utf8 = [Text.UTF8Encoding]::new($false)
    try {
        $copies = Join-Path $stage 'recipients'
        [void][IO.Directory]::CreateDirectory($copies)
        $ledger = @(foreach ($recipient in $Recipients) {
            $raw = [byte[]]::new(32)
            $rng.GetBytes($raw)
            $token = [Convert]::ToBase64String($raw).TrimEnd('=').Replace('+','-').Replace('/','_')
            $hash = [BitConverter]::ToString($sha.ComputeHash($utf8.GetBytes($token))).Replace('-','').ToLowerInvariant()
            $lines = @()
            if ($recipient.name) { $lines += "Name: $($recipient.name)" }
            if ($recipient.email) { $lines += "Email: $($recipient.email)" }
            $lines += "Token: $token"
            [IO.File]::WriteAllLines((Join-Path $copies $recipient.filename), [string[]]$lines, $utf8)
            [pscustomobject]@{name=$recipient.name;email=$recipient.email;file=$recipient.filename;sha256=$hash;expires_at=$ExpiresAt}
        })
        $tokens = @($ledger | Select-Object sha256,expires_at)
        [IO.File]::WriteAllText((Join-Path $stage 'token.json'), (@{tokens=$tokens} | ConvertTo-Json -Depth 4), $utf8)
        [IO.File]::WriteAllText((Join-Path $stage 'token-assignments.json'), (ConvertTo-Json -InputObject $ledger -Depth 4), $utf8)
        [IO.Directory]::Move($stage, $output.Target)
        $output.Target
    } finally {
        $rng.Dispose()
        $sha.Dispose()
        if ([IO.Directory]::Exists($stage)) { [IO.Directory]::Delete($stage, $true) }
    }
}

function New-PairSignedDistribution {
    param([string]$OpenSsl, [string]$Parent, [string]$DnsName,
          [string]$Settings, [string]$Tokens, [string]$SigningKey, [string]$Password,
          [int]$SettingsGeneration, [int]$TokenGeneration, [long]$ExpiresAt)
    if ($DnsName.Length -gt 253 -or $DnsName -cnotmatch '\A(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?\z' -or
        $SettingsGeneration -lt 1 -or $TokenGeneration -lt 1 -or $ExpiresAt -le [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() -or
        -not $Password -or $Password -match '[\r\n]') { throw 'Invalid distribution signing settings.' }

    $output = New-PairPrivateStage $Parent 'pair-gateway-signed'
    $stage = $output.Stage
    try {
        Copy-PairGatewayInput $SigningKey (Join-Path $stage 'signing.pem')
        $keyPath = Join-Path $stage 'signing.pem'
        if ([IO.File]::ReadAllText($keyPath) -notmatch '\A-----BEGIN ENCRYPTED PRIVATE KEY-----') {
            throw 'Select the encrypted distribution signing private key.'
        }
        $utf8 = [Text.UTF8Encoding]::new($false)
        $documents = @(
            @{Source=$Settings;Name='pair-gateway.json';Kind='pair-gateway-settings';Generation=$SettingsGeneration},
            @{Source=$Tokens;Name='token.json';Kind='pair-gateway-tokens';Generation=$TokenGeneration}
        )
        foreach ($document in $documents) {
            $inputPath = Join-Path $stage 'input.json'
            Copy-PairGatewayInput $document.Source $inputPath
            $data = [IO.File]::ReadAllText($inputPath) | ConvertFrom-Json -ErrorAction Stop
            if ($document.Kind -eq 'pair-gateway-settings') {
                $fields=@('schema','generation','enabled','virtual_ipv4','dns_name','virtual_router_id','client_ipv4_networks','readiness_model_ids')
                $properties=@($data.PSObject.Properties.Name)
                if ($properties.Count -ne $fields.Count -or @($fields | Where-Object {$_ -cnotin $properties}).Count -or
                    $data.schema -isnot [int] -and $data.schema -isnot [long] -or
                    $data.schema -ne 1 -or $data.generation -isnot [int] -and $data.generation -isnot [long] -or
                    $data.dns_name -cne $DnsName -or $data.generation -ne $SettingsGeneration) {
                    throw 'Gateway settings require the expected fields, DNS name and generation.'
                }
            } else {
                $entries=if ($null -ne $data -and $data.PSObject.Properties['tokens']) {
                    if (@($data.PSObject.Properties).Count -ne 1 -or $data.tokens -isnot [array]) {throw 'Invalid token list.'}
                    $data.tokens
                } else { $data }
                $seen=@{}
                foreach ($entry in @($entries | Where-Object {$null -ne $_})) {
                    if (@($entry.PSObject.Properties).Count -ne 2 -or -not $entry.PSObject.Properties['sha256'] -or
                        -not $entry.PSObject.Properties['expires_at'] -or $entry.sha256 -isnot [string] -or
                        $entry.sha256 -cnotmatch '\A[0-9a-f]{64}\z' -or $seen.ContainsKey($entry.sha256) -or
                        ($entry.expires_at -isnot [int] -and $entry.expires_at -isnot [long]) -or $entry.expires_at -lt 1) {
                        throw 'Invalid or duplicate token metadata.'
                    }
                    $seen[$entry.sha256]=$true
                }
                if ($null -eq $data -or $data -is [array]) {throw 'Expected a token JSON object.'}
            }
            $payload = [ordered]@{schema=1;kind=$document.Kind;dns_name=$DnsName;generation=$document.Generation;expires_at=$ExpiresAt;data=$data}
            $payloadBytes = $utf8.GetBytes(($payload | ConvertTo-Json -Depth 12 -Compress))
            [IO.File]::WriteAllBytes((Join-Path $stage 'payload.json'), $payloadBytes)
            Invoke-GatewayOpenSsl $OpenSsl $stage @('dgst','-sha256','-sign','signing.pem','-passin','stdin','-out','signature.bin','payload.json') $Password
            $sig = [IO.File]::ReadAllBytes((Join-Path $stage 'signature.bin'))
            $envelope = [ordered]@{payload=[Convert]::ToBase64String($payloadBytes);signature=[Convert]::ToBase64String($sig)}
            $result = ($envelope | ConvertTo-Json -Compress) + "`n"
            if ($sig.Length -gt 8192 -or $utf8.GetByteCount($result) -gt 1MB) {throw 'Signed document exceeds size limit.'}
            [IO.File]::WriteAllText((Join-Path $stage $document.Name), $result, $utf8)
            foreach ($name in 'input.json','payload.json','signature.bin') { [IO.File]::Delete((Join-Path $stage $name)) }
        }
        [IO.File]::Delete($keyPath)
        $publish = Join-Path $stage $DnsName
        [void][IO.Directory]::CreateDirectory($publish)
        foreach ($name in 'pair-gateway.json','token.json') {
            [IO.File]::Move((Join-Path $stage $name), (Join-Path $publish $name))
        }
        [IO.Directory]::Move($stage, $output.Target)
        Join-Path $output.Target $DnsName
    } finally {
        if ([IO.Directory]::Exists($stage)) { [IO.Directory]::Delete($stage, $true) }
    }
}
