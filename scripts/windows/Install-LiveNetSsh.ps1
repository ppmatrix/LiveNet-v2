# Run as the Windows user who will open SSH links.
#Requires -Version 5.1
[CmdletBinding()]
param([switch]$Uninstall)

$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSEdition -ne 'Desktop' -or
    ([Environment]::Is64BitOperatingSystem -and -not [Environment]::Is64BitProcess)) {
    throw 'Use the native Windows PowerShell 5.1 (powershell.exe).'
}

$keyPath = 'Software\Classes\livenet-ssh'
$directory = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'LiveNet\SshLauncher'
$exe = Join-Path $directory 'LiveNetSsh.exe'
$owner = 'LiveNet v2 SSH launcher'
$registry = [Microsoft.Win32.Registry]::CurrentUser
$existing = $registry.OpenSubKey($keyPath)
if ($null -ne $existing) {
    try {
        if ($existing.GetValue('LiveNetOwner') -cne $owner) {
            throw 'The livenet-ssh protocol already belongs to another application.'
        }
    } finally {
        $existing.Dispose()
    }
}

if ($Uninstall) {
    $registry.DeleteSubKeyTree($keyPath, $false)
    if (Test-Path -LiteralPath $exe) {
        Remove-Item -LiteralPath $exe
    }
    Write-Output 'LiveNet SSH launcher removed for this Windows user.'
    return
}

$ssh = Join-Path ([Environment]::SystemDirectory) 'OpenSSH\ssh.exe'
if (!(Test-Path -LiteralPath $ssh -PathType Leaf)) {
    throw 'Windows OpenSSH Client (System32\OpenSSH\ssh.exe) was not found.'
}

$source = @'
using System;
using System.Diagnostics;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;

public static class LiveNetSshLauncher
{
    private static readonly Regex Link =
        new Regex(@"\Alivenet-ssh:([A-Za-z0-9][A-Za-z0-9._-]{0,252})\z", RegexOptions.CultureInvariant);

    [DllImport("kernel32.dll")]
    private static extern uint GetConsoleCP();

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AllocConsole();

    private static string AliasFrom(string[] args)
    {
        if (args.Length != 1 || args[0].Length > 265)
            return null;
        Match match = Link.Match(args[0]);
        return match.Success ? match.Groups[1].Value : null;
    }

    private static string LaunchAlias(string[] args, string commandLine)
    {
        string alias = AliasFrom(args);
        // Verify the exact quoted URI from the registry command too. The
        // Windows argument parser may have removed unexpected quotes.
        return alias != null && commandLine.EndsWith(" \"" + args[0] + "\"", StringComparison.Ordinal)
            ? alias : null;
    }

    public static void SelfTest()
    {
        if (AliasFrom(new[] { "livenet-ssh:pve02_Admin.lan" }) != "pve02_Admin.lan" ||
            AliasFrom(new[] { "livenet-ssh:" + new string('a', 253) }) == null)
            throw new InvalidOperationException("The launcher rejected a valid alias.");

        foreach (string input in new[] {
            "", "livenet-ssh:", "livenet-ssh:-F", "livenet-ssh:pve02 -F file",
            "livenet-ssh:pve02%20-F", "livenet-ssh:%70ve02", "livenet-ssh://pve02",
            "livenet-ssh:pve02/", "livenet-ssh:pve02?x=y", "livenet-ssh:pve02#x",
            "livenet-ssh:user@pve02", "livenet-ssh:pve02\n", "livenet-ssh:pve02\"",
            "livenet-ssh:pve02&whoami", "https:pve02", "livenet-ssh:" + new string('a', 254)
        })
            if (AliasFrom(new[] { input }) != null)
                throw new InvalidOperationException("The launcher accepted a malformed URI.");

        if (AliasFrom(new string[0]) != null ||
            AliasFrom(new[] { "livenet-ssh:pve02", "-F" }) != null)
            throw new InvalidOperationException("The launcher accepted the wrong argument count.");

        string[] uri = { "livenet-ssh:pve02" };
        if (LaunchAlias(uri, "LiveNetSsh.exe \"livenet-ssh:pve02\"") != "pve02" ||
            LaunchAlias(uri, "LiveNetSsh.exe \"livenet-ssh:pve\"02\"") != null)
            throw new InvalidOperationException("The launcher did not enforce the registry command format.");
    }

    public static int Main(string[] args)
    {
        string alias = LaunchAlias(args, Environment.CommandLine);
        if (alias == null)
            return 2;

        // A console executable inherits a terminal when there is one.
        if (GetConsoleCP() == 0 && !AllocConsole())
            return 1;

        var start = new ProcessStartInfo {
            FileName = Path.Combine(Environment.SystemDirectory, @"OpenSSH\ssh.exe"),
            // Windows takes a command-line string. This grammar has no whitespace,
            // quotes or leading hyphen, so this is exactly one positional argument.
            Arguments = alias,
            WorkingDirectory = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
            UseShellExecute = false,
            CreateNoWindow = false
        };
        try
        {
            using (Process ssh = Process.Start(start))
            {
                ssh.WaitForExit();
                return ssh.ExitCode;
            }
        }
        catch (Win32Exception error)
        {
            Console.Error.WriteLine("Unable to start Windows OpenSSH: " + error.Message);
            return 1;
        }
    }
}
'@

$temp = Join-Path ([IO.Path]::GetTempPath()) ('livenet-ssh-' + [Guid]::NewGuid().ToString('N'))
[void](New-Item -ItemType Directory -Path $temp)
try {
    $candidate = Join-Path $temp 'LiveNetSsh.exe'
    Add-Type -TypeDefinition $source -OutputType ConsoleApplication -OutputAssembly $candidate
    $type = [Reflection.Assembly]::Load([IO.File]::ReadAllBytes($candidate)).GetType('LiveNetSshLauncher', $true)
    [void]$type.GetMethod('SelfTest').Invoke($null, @())
    [void](New-Item -ItemType Directory -Path $directory -Force)
    Copy-Item -LiteralPath $candidate -Destination $exe -Force
} finally {
    Remove-Item -LiteralPath $temp -Recurse -Force
}

$key = $registry.CreateSubKey($keyPath)
try {
    $key.SetValue('LiveNetOwner', $owner)
    $key.SetValue('', 'URL:LiveNet SSH')
    $key.SetValue('URL Protocol', '')
    $command = $key.CreateSubKey('shell\open\command')
    try {
        $command.SetValue('', ('"{0}" "%1"' -f $exe))
    } finally {
        $command.Dispose()
    }
} finally {
    $key.Dispose()
}
Write-Output 'LiveNet SSH launcher installed for this Windows user. URI validation tests passed.'
