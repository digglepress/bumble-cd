"""Exercise the actual installer helper against a disposable filesystem."""

import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless

from django.test import SimpleTestCase

REPO = Path(__file__).resolve().parents[1]
FSTAB = b"# /old-swap none swap defaults 0 0\nUUID=root / ext4 defaults 0 1"
ENTRY = b"/swapfile none swap sw,nofail 0 0"

# Keep filesystem operations real. Stub block allocation and kernel operations
# so no test needs root privileges or touches the runner's swap configuration.
HARNESS = r"""
source ./manager-swap.sh
df() { printf 'Filesystem blocks used available capacity mounted\nroot 0 0 %s 0 /\n' "$FREE"; }
stat() { echo "$FILESYSTEM"; }
chattr() { echo "chattr $*" >> calls; }
systemctl() {
    case "$1" in
        list-unit-files)
            [[ "$FAIL" != systemctl && "$*" != *--type=swap* ]] || return 1
            echo "ssh.service enabled enabled"
            echo "$UNITS"
            ;;
        daemon-reload) echo reload >> calls ;;
        *) return 1 ;;
    esac
}
dd() {
    echo "dd $*" >> calls
    [[ "$FAIL" != dd ]] || return 1
    printf 'allocated' > ./swapfile
}
mkswap() {
    echo mkswap >> calls
    [[ "$1" == ./swapfile && "$FAIL" != mkswap ]]
}
swapon() {
    echo swapon >> calls
    [[ "$1" == ./swapfile && "$FAIL" != swapon ]] || return 1
    ! grep -q '^/swapfile ' etc/fstab || return 1
    echo '/swapfile file 1048572 0 -1' >> proc/swaps
}
configure_manager_swap .
"""


@skipUnless(shutil.which("bash"), "Installer requires Bash")
class ManagerSwapTests(SimpleTestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ("proc", "etc", "run/systemd/system"):
            (self.root / name).mkdir(parents=True)
        shutil.copyfile(REPO / "deploy/manager-swap.sh", self.root / "manager-swap.sh")
        self.fstab = self.root / "etc/fstab"
        self.fstab.write_bytes(FSTAB)
        self.swapfile = self.root / "swapfile"
        self.swaps = self.root / "proc/swaps"
        self.swaps.write_bytes(b"Filename Type Size Used Priority\n")
        self.calls = self.root / "calls"
        self.calls.touch()

    def run_helper(self, *, ram=952, free=4096, units="", filesystem="ext4", fail="", success=True):
        (self.root / "proc/meminfo").write_bytes(f"MemTotal: {ram * 1024} kB\n".encode())
        result = subprocess.run(
            ["bash", "-s"], cwd=self.root, input=HARNESS, capture_output=True, text=True,
            env=dict(os.environ, FREE=str(free * 1024), UNITS=units, FILESYSTEM=filesystem, FAIL=fail),
        )
        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
        return result.stdout

    def test_enable_once_on_nominal_one_gib_manager(self):
        self.assertIn("1 GiB enabled", self.run_helper())
        self.assertEqual(self.fstab.read_bytes(), FSTAB + b"\n" + ENTRY + b"\n")
        self.assertEqual(self.swapfile.read_bytes(), b"allocated")
        if os.name == "posix":
            self.assertEqual(self.swapfile.stat().st_mode & 0o777, 0o600)
        self.run_helper()
        self.assertEqual(self.fstab.read_bytes().count(ENTRY), 1)
        self.assertEqual(self.calls.read_text().splitlines(), [
            "dd if=/dev/zero of=./swapfile bs=1048576 count=1024 status=none",
            "mkswap", "swapon", "reload",
        ])

    def test_exact_one_gib_without_systemd_and_with_btrfs(self):
        (self.root / "run/systemd/system").rmdir()
        self.run_helper(ram=1024, filesystem="btrfs")
        self.assertTrue(self.calls.read_text().startswith("chattr +C ./swapfile\n"))
        self.assertNotIn("reload", self.calls.read_text())
        self.assertIn(ENTRY, self.fstab.read_bytes())

    def test_skip_other_ram_sizes(self):
        for ram in (512, 768, 1025, 2048):
            with self.subTest(ram=ram):
                self.run_helper(ram=ram)
        self.assertFalse(self.swapfile.exists())
        self.assertEqual(self.calls.read_bytes(), b"")
        self.assertEqual(self.fstab.read_bytes(), FSTAB)

    def test_preserve_existing_swap_even_if_inactive(self):
        self.run_helper(units="dev-sdb2.swap enabled enabled")
        with self.swaps.open("ab") as file:
            file.write(b"/dev/zram0 partition 524288 0 100\n")
        self.run_helper()
        self.swaps.write_bytes(b"Filename Type Size Used Priority\n")
        configured = FSTAB + b"\n  UUID=existing\tnone\tswap\tnoauto 0 0\n"
        self.fstab.write_bytes(configured)
        self.run_helper()
        self.assertFalse(self.swapfile.exists())
        self.assertEqual(self.calls.read_bytes(), b"")
        self.assertEqual(self.fstab.read_bytes(), configured)

    def test_never_overwrite_existing_file(self):
        self.swapfile.write_bytes(b"unrelated")
        self.run_helper(success=False)
        self.assertEqual(self.swapfile.read_bytes(), b"unrelated")
        self.assertEqual(self.calls.read_bytes(), b"")
        self.assertEqual(self.fstab.read_bytes(), FSTAB)

    @skipUnless(os.name == "posix", "Requires POSIX symlink support")
    def test_never_follow_a_dangling_swapfile_link(self):
        target = self.root / "other"
        self.swapfile.symlink_to(target)
        self.run_helper(success=False)
        self.assertTrue(self.swapfile.is_symlink())
        self.assertFalse(target.exists())
        self.assertEqual(self.fstab.read_bytes(), FSTAB)

    def test_skip_when_memory_or_swap_cannot_be_determined(self):
        self.run_helper(ram=0, success=False)
        self.run_helper(fail="systemctl", success=False)
        self.swaps.unlink()
        self.run_helper(success=False)
        self.assertFalse(self.swapfile.exists())
        self.assertEqual(self.fstab.read_bytes(), FSTAB)
        self.assertEqual(self.calls.read_bytes(), b"")

    def test_no_disk_space_or_failed_setup_leaves_no_file_or_boot_entry(self):
        self.run_helper(free=1500, success=False)
        self.assertEqual(self.calls.read_bytes(), b"")
        for failure in ("dd", "mkswap", "swapon"):
            with self.subTest(failure=failure):
                self.run_helper(fail=failure, success=False)
                self.assertFalse(self.swapfile.exists())
                self.assertEqual(list(self.fstab.parent.iterdir()), [self.fstab])
                self.assertEqual(self.fstab.read_bytes(), FSTAB)
                self.assertNotIn("reload", self.calls.read_text())
