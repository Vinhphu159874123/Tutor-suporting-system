#requires -Version 7.4
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$KeyPath,

    [Parameter(Mandatory)]
    [string]$SecretsFile,

    [ValidateRange(1, 100)]
    [int]$ExpectedNodes = 3
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$terraformDir = Join-Path $PSScriptRoot 'terraform'
$kubeconfig = Join-Path $terraformDir 'kubeconfig.yaml'
$applicationFile = Join-Path $root 'argocd/tutor-app.yaml'
$KeyPath = (Resolve-Path -LiteralPath $KeyPath).Path
$SecretsFile = (Resolve-Path -LiteralPath $SecretsFile).Path
$argoInstall = 'https://raw.githubusercontent.com/argoproj/argo-cd/v3.6.6/manifests/install.yaml'

function Invoke-Checked {
    param([string]$Command, [string[]]$Arguments, [string]$InputText)
    if ($PSBoundParameters.ContainsKey('InputText')) {
        $InputText | & $Command @Arguments
    } else {
        & $Command @Arguments
    }
    if ($LASTEXITCODE -ne 0) {
        throw "$Command failed with exit code $LASTEXITCODE."
    }
}

function Invoke-Kubectl {
    param([string[]]$Arguments, [string]$InputText)
    $options = @('--kubeconfig', $kubeconfig) + $Arguments
    if ($PSBoundParameters.ContainsKey('InputText')) {
        Invoke-Checked kubectl $options -InputText $InputText
    } else {
        Invoke-Checked kubectl $options
    }
}

function Wait-For {
    param([string]$Description, [scriptblock]$Check, [int]$Minutes = 12)
    $timer = [System.Diagnostics.Stopwatch]::StartNew()
    do {
        if (& $Check) { return }
        Start-Sleep -Seconds 10
    } while ($timer.Elapsed.TotalMinutes -lt $Minutes)
    throw "Timed out waiting for $Description. Fix the cause and run this script again."
}

function New-TutorSecret {
    param([string]$Name, [hashtable]$Values)
    $manifest = @{
        apiVersion = 'v1'
        kind = 'Secret'
        metadata = @{ name = $Name; namespace = 'tutor' }
        type = 'Opaque'
        stringData = $Values
    } | ConvertTo-Json -Depth 5 -Compress
    Invoke-Kubectl @('create', '-f', '-') -InputText $manifest
}

Get-Command git, terraform, kubectl, scp | Out-Null
if (!(Test-Path -LiteralPath (Join-Path $terraformDir 'terraform.tfvars') -PathType Leaf)) {
    throw 'Create infra/terraform/terraform.tfvars from the example before deploying.'
}

# Read only the three Supabase settings the manifest needs. Keep their values out of command arguments.
$requiredNames = @('DATABASE_URL', 'SUPABASE_ANON_KEY', 'SUPABASE_SERVICE_ROLE_KEY')
$settings = @{}
foreach ($line in Get-Content -LiteralPath $SecretsFile) {
    if ($line -match '^\s*(?:export\s+)?(DATABASE_URL|SUPABASE_ANON_KEY|SUPABASE_SERVICE_ROLE_KEY)\s*=\s*(.*)$') {
        $name = $Matches[1]
        $value = $Matches[2].Trim()
        if ($value -match '^([''"])(.*)\1$') { $value = $Matches[2] }
        $settings[$name] = $value
    }
}
foreach ($name in $requiredNames) {
    if ([string]::IsNullOrWhiteSpace($settings[$name])) {
        throw "Missing $name in the supplied secrets file."
    }
}

# Argo CD reads the remote branch. Check its Kustomize base before creating AWS resources.
Invoke-Checked git @('-C', $root, 'fetch', '--quiet', 'origin', 'AWS_Hosting')
& git -C $root cat-file -e 'origin/AWS_Hosting:k8s/kustomization.yaml' 2>$null
if ($LASTEXITCODE -ne 0) {
    throw 'Publish k8s/kustomization.yaml to origin/AWS_Hosting before the first deployment.'
}

$publicIp = (Invoke-RestMethod -Uri 'https://checkip.amazonaws.com' -TimeoutSec 10).Trim()
$parsedIp = $null
if (![System.Net.IPAddress]::TryParse($publicIp, [ref]$parsedIp) -or
    $parsedIp.AddressFamily -ne [System.Net.Sockets.AddressFamily]::InterNetwork) {
    throw 'Could not determine the current public IPv4 address.'
}

Write-Host 'Applying AWS infrastructure. Review the Terraform plan at its confirmation prompt.'
Invoke-Checked terraform @("-chdir=$terraformDir", 'init', '-input=false')
Invoke-Checked terraform @("-chdir=$terraformDir", 'apply', "-var=admin_cidr=$publicIp/32")
$controlPlane = (Invoke-Checked terraform @("-chdir=$terraformDir", 'output', '-raw', 'control_plane_public_ip')).Trim()
$nlb = (Invoke-Checked terraform @("-chdir=$terraformDir", 'output', '-raw', 'ingress_nlb_dns')).Trim()
if ($nlb -notmatch '^[a-zA-Z0-9.-]+$') { throw 'Terraform did not return a valid NLB hostname.' }

Write-Host 'Waiting for RKE2 kubeconfig and Kubernetes nodes.'
$tempConfig = New-TemporaryFile
try {
    Wait-For 'the RKE2 kubeconfig over SSH' {
        & scp -q -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new -i $KeyPath "ubuntu@${controlPlane}:/etc/rancher/rke2/rke2.yaml" $tempConfig.FullName 2>$null
        $LASTEXITCODE -eq 0
    }
    $configText = Get-Content -Raw -LiteralPath $tempConfig.FullName
    if (!$configText.Contains('https://127.0.0.1:6443')) {
        throw 'The downloaded RKE2 kubeconfig has an unexpected API endpoint.'
    }
    $configText.Replace('https://127.0.0.1:6443', "https://${controlPlane}:6443") |
        Set-Content -LiteralPath $kubeconfig -Encoding utf8
} finally {
    Remove-Item -LiteralPath $tempConfig.FullName
}

Wait-For "$ExpectedNodes Ready Kubernetes nodes" {
    $nodes = & kubectl --kubeconfig $kubeconfig --request-timeout=5s get nodes -o json 2>$null
    if ($LASTEXITCODE -ne 0) { return $false }
    $nodeList = $nodes | ConvertFrom-Json
    $ready = @($nodeList.items | Where-Object {
        $_.status.conditions | Where-Object { $_.type -eq 'Ready' -and $_.status -eq 'True' }
    })
    return $ready.Count -ge $ExpectedNodes
}

foreach ($namespace in @('tutor', 'argocd')) {
    $manifest = Invoke-Kubectl @('create', 'namespace', $namespace, '--dry-run=client', '-o', 'json')
    Invoke-Kubectl @('apply', '-f', '-') -InputText ($manifest -join "`n")
}

Write-Host 'Checking application secrets.'
$redis = Invoke-Kubectl @('-n', 'tutor', 'get', 'secret', 'redis-secret', '--ignore-not-found', '-o', 'json')
$backend = Invoke-Kubectl @('-n', 'tutor', 'get', 'secret', 'backend-secret', '--ignore-not-found', '-o', 'name')
if (!$redis -and $backend) {
    throw 'backend-secret exists but redis-secret is missing. Restore the matching redis-secret before continuing.'
}
if ($redis) {
    $encodedPassword = ($redis | ConvertFrom-Json -AsHashtable).data.REDIS_PASSWORD
    if (!$encodedPassword) { throw 'redis-secret is missing REDIS_PASSWORD.' }
    $redisPassword = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encodedPassword))
} else {
    $redisPassword = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
    New-TutorSecret -Name 'redis-secret' -Values @{ REDIS_PASSWORD = $redisPassword }
}
if (!$backend) {
    $settings['REDIS_URL'] = 'redis://:{0}@redis:6379/0' -f [Uri]::EscapeDataString($redisPassword)
    $settings['JWT_SECRET_KEY'] = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
    New-TutorSecret -Name 'backend-secret' -Values $settings
}

Write-Host 'Installing Argo CD and registering the Tutor application.'
Invoke-Kubectl @('-n', 'argocd', 'apply', '--server-side', '-f', $argoInstall)
Invoke-Kubectl @('wait', '--for=condition=Established', 'crd/applications.argoproj.io', '--timeout=2m')
Invoke-Kubectl @('-n', 'argocd', 'rollout', 'status', 'deployment/argocd-repo-server', '--timeout=5m')
Invoke-Kubectl @('-n', 'argocd', 'rollout', 'status', 'statefulset/argocd-application-controller', '--timeout=5m')

$applicationPatch = @{
    spec = @{
        source = @{
            kustomize = @{
                patches = @(
                    @{
                        target = @{ kind = 'Ingress'; name = 'tutor'; namespace = 'tutor' }
                        patch = "[{`"op`":`"replace`",`"path`":`"/spec/rules/0/host`",`"value`":`"$nlb`"}]"
                    }
                    @{
                        target = @{ kind = 'ConfigMap'; name = 'backend-config'; namespace = 'tutor' }
                        patch = "[{`"op`":`"replace`",`"path`":`"/data/ALLOWED_ORIGINS`",`"value`":`"http://$nlb`"}]"
                    }
                )
            }
        }
    }
} | ConvertTo-Json -Depth 10 -Compress
$application = Invoke-Checked kubectl @('patch', '--local', '-f', $applicationFile, '--type=merge', '--patch', $applicationPatch, '-o', 'json')
Invoke-Kubectl @('apply', '-f', '-') -InputText ($application -join "`n")

Wait-For 'Argo CD to report Synced and Healthy' {
    $result = Invoke-Kubectl @('-n', 'argocd', 'get', 'application', 'tutor', '--request-timeout=5s', '-o', 'json')
    $status = ($result | ConvertFrom-Json).status
    $ingressHost = Invoke-Kubectl @('-n', 'tutor', 'get', 'ingress', 'tutor', '--ignore-not-found', '-o', 'jsonpath={.spec.rules[0].host}')
    return $status.sync.status -eq 'Synced' -and $status.health.status -eq 'Healthy' -and $ingressHost -eq $nlb
}

Wait-For 'an HTTP response from Tutor through the NLB' {
    try {
        (Invoke-WebRequest -Uri "http://$nlb/" -TimeoutSec 5 -SkipHttpErrorCheck).StatusCode -eq 200
    } catch {
        return $false
    }
}

Write-Host "Tutor is synced and healthy. Website URL: http://$nlb"
Write-Host "Kubeconfig: $kubeconfig"
