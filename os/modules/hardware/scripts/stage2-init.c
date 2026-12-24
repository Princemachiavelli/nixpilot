/*
 * Compiled NixOS stage-2 init + cold-boot activation for comma four (agnos-mainline).
 * Replaces bash stage-2-init.sh + $systemConfig/activate on cold boot (~320ms -> ~30-50ms)
 * using direct syscalls (LOOP_CONFIGURE + erofs + overlayfs /etc + write-if-changed).
 * Automatically falls back to $systemConfig/init.sh on any error or boot.debugtrace.
 */
#define _GNU_SOURCE

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <linux/loop.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#include "stage2_config.h"

static int kmsg_fd = -1;
static bool etc_overlay_mounted = false;

static void klog(int level, const char *fmt, ...) {
  char buf[512];
  int off = snprintf(buf, sizeof(buf), "<%d>nixpilot-stage2: ", level);
  if (off < 0 || (size_t)off >= sizeof(buf)) return;
  va_list ap;
  va_start(ap, fmt);
  int n = vsnprintf(buf + off, sizeof(buf) - (size_t)off, fmt, ap);
  va_end(ap);
  if (n < 0) return;
  size_t total = (size_t)off + (size_t)n;
  if (total >= sizeof(buf)) total = sizeof(buf) - 1;
  if (kmsg_fd >= 0) {
    ssize_t unused = write(kmsg_fd, buf, total);
    (void)unused;
  } else {
    ssize_t unused = write(STDERR_FILENO, buf + 3, total > 3 ? total - 3 : 0);
    (void)unused;
  }
}

static int mkdir_p(const char *path, mode_t mode) {
  char tmp[PATH_MAX];
  size_t len = strlen(path);
  if (len == 0 || len >= sizeof(tmp)) {
    errno = ENAMETOOLONG;
    return -1;
  }
  memcpy(tmp, path, len + 1);
  for (char *p = tmp + 1; *p; p++) {
    if (*p == '/') {
      *p = '\0';
      if (mkdir(tmp, 0755) != 0 && errno != EEXIST) return -1;
      *p = '/';
    }
  }
  if (mkdir(tmp, mode) != 0 && errno != EEXIST) return -1;
  return 0;
}

static int write_all(int fd, const void *buf, size_t len) {
  const char *p = (const char *)buf;
  while (len > 0) {
    ssize_t n = write(fd, p, len);
    if (n < 0) {
      if (errno == EINTR) continue;
      return -1;
    }
    p += n;
    len -= (size_t)n;
  }
  return 0;
}

static int write_if_changed(const char *path, const char *data, size_t len, mode_t mode) {
  int fd = open(path, O_RDONLY | O_CLOEXEC);
  if (fd >= 0) {
    struct stat st;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && (size_t)st.st_size == len) {
      char buf[4096];
      if (len <= sizeof(buf)) {
        ssize_t n = read(fd, buf, len);
        if (n == (ssize_t)len && memcmp(buf, data, len) == 0) {
          close(fd);
          return 0;
        }
      }
    }
    close(fd);
  }
  char tmp[PATH_MAX + 32];
  int ret = snprintf(tmp, sizeof(tmp), "%s.stage2.tmp", path);
  if (ret < 0 || (size_t)ret >= sizeof(tmp)) {
    errno = ENAMETOOLONG;
    return -1;
  }
  unlink(tmp);
  fd = open(tmp, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, mode);
  if (fd < 0) return -1;
  int rc = write_all(fd, data, len);
  if (rc == 0) rc = fsync(fd);
  int saved = errno;
  if (close(fd) != 0 && rc == 0) {
    rc = -1;
    saved = errno;
  }
  if (rc != 0) {
    unlink(tmp);
    errno = saved;
    return -1;
  }
  if (rename(tmp, path) != 0) {
    saved = errno;
    unlink(tmp);
    errno = saved;
    return -1;
  }
  return 0;
}

static void write_sysfs_if_exists(const char *path, const char *data, size_t len) {
  int fd = open(path, O_WRONLY | O_CLOEXEC);
  if (fd < 0) return;
  (void)write_all(fd, data, len);
  close(fd);
}

static int touch_if_missing(const char *path, mode_t mode) {
  if (access(path, F_OK) == 0) return 0;
  int fd = open(path, O_WRONLY | O_CREAT | O_CLOEXEC, mode);
  if (fd < 0) return -1;
  close(fd);
  return 0;
}

static int symlink_atomic_if_changed(const char *link_path, const char *target) {
  char cur[PATH_MAX];
  ssize_t n = readlink(link_path, cur, sizeof(cur) - 1);
  if (n >= 0) {
    cur[n] = '\0';
    if (strcmp(cur, target) == 0) return 0;
  }
  char tmp[PATH_MAX + 32];
  int ret = snprintf(tmp, sizeof(tmp), "%s.stage2.tmp", link_path);
  if (ret < 0 || (size_t)ret >= sizeof(tmp)) {
    errno = ENAMETOOLONG;
    return -1;
  }
  unlink(tmp);
  if (symlink(target, tmp) != 0) return -1;
  if (rename(tmp, link_path) != 0) {
    int saved = errno;
    unlink(tmp);
    errno = saved;
    return -1;
  }
  return 0;
}

static void cleanup_bin_tmp(void) {
  struct stat st;
  if (lstat("/.bin.tmp", &st) != 0) return;
  if (S_ISDIR(st.st_mode)) {
    DIR *dir = opendir("/.bin.tmp");
    if (dir) {
      int dfd = dirfd(dir);
      struct dirent *de;
      while ((de = readdir(dir)) != NULL) {
        if (strcmp(de->d_name, ".") == 0 || strcmp(de->d_name, "..") == 0) continue;
        (void)unlinkat(dfd, de->d_name, 0);
      }
      closedir(dir);
    }
    (void)rmdir("/.bin.tmp");
  } else {
    (void)unlink("/.bin.tmp");
  }
}

static int setup_bin_symlink(void) {
  cleanup_bin_tmp();
  char cur[PATH_MAX];
  ssize_t n = readlink("/bin", cur, sizeof(cur) - 1);
  if (n >= 0) {
    cur[n] = '\0';
    if (strcmp(cur, "usr/bin") == 0) return 0;
  }
  if (symlink("usr/bin", "/.bin.tmp") != 0) return -1;

  struct stat st;
  if (lstat("/bin", &st) == 0 && S_ISDIR(st.st_mode)) {
    if (renameat2(AT_FDCWD, "/.bin.tmp", AT_FDCWD, "/bin", RENAME_EXCHANGE) != 0) {
      int saved = errno;
      unlink("/.bin.tmp");
      errno = saved;
      return -1;
    }
    cleanup_bin_tmp();
    return 0;
  }
  if (rename("/.bin.tmp", "/bin") != 0) {
    int saved = errno;
    unlink("/.bin.tmp");
    errno = saved;
    return -1;
  }
  return 0;
}

static int run_cmd(char *const argv[]) {
  pid_t pid = fork();
  if (pid < 0) return -1;
  if (pid == 0) {
    execv(argv[0], argv);
    _exit(127);
  }
  int status = 0;
  while (waitpid(pid, &status, 0) < 0) {
    if (errno == EINTR) continue;
    return -1;
  }
  if (!WIFEXITED(status) || WEXITSTATUS(status) != 0) {
    errno = EIO;
    return -1;
  }
  return 0;
}

static bool cmdline_has_token(const char *token) {
  int fd = open("/proc/cmdline", O_RDONLY | O_CLOEXEC);
  if (fd < 0) return false;
  char buf[4096];
  ssize_t n = read(fd, buf, sizeof(buf) - 1);
  close(fd);
  if (n <= 0) return false;
  buf[n] = '\0';
  size_t tlen = strlen(token);
  const char *p = buf;
  while (*p) {
    while (*p == ' ' || *p == '\t' || *p == '\n') p++;
    const char *start = p;
    while (*p && *p != ' ' && *p != '\t' && *p != '\n') p++;
    if ((size_t)(p - start) == tlen && memcmp(start, token, tlen) == 0) return true;
  }
  return false;
}

static int mount_etc_overlay(void) {
  if (mkdir("/etc", 0755) != 0 && errno != EEXIST) return -1;
#if ETC_OVERLAY_MUTABLE
  if (mkdir_p("/.rw-etc/upper", 0755) != 0) return -1;
  if (mkdir_p("/.rw-etc/work", 0755) != 0) return -1;
#endif
  if (mkdir("/run/nixos-etc-metadata", 0755) != 0 && errno != EEXIST) return -1;

  int ctl = open("/dev/loop-control", O_RDWR | O_CLOEXEC);
  if (ctl < 0) return -1;
  int devnr = ioctl(ctl, LOOP_CTL_GET_FREE);
  int saved = errno;
  close(ctl);
  if (devnr < 0) {
    errno = saved;
    return -1;
  }

  char loop_dev[64];
  snprintf(loop_dev, sizeof(loop_dev), "/dev/loop%d", devnr);
  int lfd = open(loop_dev, O_RDWR | O_CLOEXEC);
  if (lfd < 0) return -1;

  int img_fd = open(ETC_METADATA_IMAGE, O_RDONLY | O_CLOEXEC);
  if (img_fd < 0) {
    saved = errno;
    close(lfd);
    errno = saved;
    return -1;
  }

  struct loop_config lc;
  memset(&lc, 0, sizeof(lc));
  lc.fd = (uint32_t)img_fd;
  lc.block_size = 4096;
  lc.info.lo_flags = LO_FLAGS_READ_ONLY | LO_FLAGS_AUTOCLEAR;
  strncpy((char *)lc.info.lo_file_name, ETC_METADATA_IMAGE, LO_NAME_SIZE - 1);

  int rc = ioctl(lfd, LOOP_CONFIGURE, &lc);
  saved = errno;
  close(img_fd);
  if (rc != 0) {
    close(lfd);
    errno = saved;
    return -1;
  }

  rc = mount(loop_dev, "/run/nixos-etc-metadata", "erofs", MS_RDONLY | MS_NOSUID | MS_NODEV, NULL);
  saved = errno;
  /* Close lfd AFTER mount() so LO_FLAGS_AUTOCLEAR keeps the loop alive until umount. */
  close(lfd);
  if (rc != 0) {
    errno = saved;
    return -1;
  }

#if ETC_OVERLAY_MUTABLE
  char *const clear_argv[] = {
    (char *)CLEAR_ETC_OPAQUE,
    (char *)"/run/nixos-etc-metadata",
    (char *)"/.rw-etc/upper",
    NULL,
  };
  if (run_cmd(clear_argv) != 0) {
    saved = errno;
    umount2("/run/nixos-etc-metadata", MNT_DETACH);
    errno = saved;
    return -1;
  }
#endif

  if (mount("overlay", "/etc", "overlay", MS_NOSUID | MS_NODEV | MS_RELATIME, ETC_OVERLAY_DATA) != 0) {
    saved = errno;
    umount2("/run/nixos-etc-metadata", MNT_DETACH);
    errno = saved;
    return -1;
  }
  etc_overlay_mounted = true;
  return 0;
}

static void get_boot_slot_suffix(char *out, size_t out_sz) {
  snprintf(out, out_sz, "_a");
  int fd = open("/proc/cmdline", O_RDONLY | O_CLOEXEC);
  if (fd < 0) return;
  char buf[4096];
  ssize_t n = read(fd, buf, sizeof(buf) - 1);
  close(fd);
  if (n <= 0) return;
  buf[n] = '\0';
  const char *p = strstr(buf, "androidboot.slot_suffix=");
  if (!p) return;
  p += strlen("androidboot.slot_suffix=");
  if (p[0] == '_' && (p[1] == 'a' || p[1] == 'b') &&
      (p[2] == '\0' || p[2] == ' ' || p[2] == '\t' || p[2] == '\n')) {
    snprintf(out, out_sz, "_%c", p[1]);
  }
}

static bool read_uevent_partname(const char *sys_entry, char *out, size_t out_sz) {
  char path[512];
  int n = snprintf(path, sizeof(path), "/sys/class/block/%.200s/uevent", sys_entry);
  if (n < 0 || (size_t)n >= sizeof(path)) return false;
  int fd = open(path, O_RDONLY | O_CLOEXEC);
  if (fd < 0) return false;
  char buf[1024];
  ssize_t r = read(fd, buf, sizeof(buf) - 1);
  close(fd);
  if (r <= 0) return false;
  buf[r] = '\0';
  const char *p = buf;
  while (*p) {
    const char *eol = strchr(p, '\n');
    size_t len = eol ? (size_t)(eol - p) : strlen(p);
    if (len > 9 && memcmp(p, "PARTNAME=", 9) == 0) {
      size_t vlen = len - 9;
      if (vlen >= out_sz) vlen = out_sz - 1;
      memcpy(out, p + 9, vlen);
      out[vlen] = '\0';
      return true;
    }
    if (!eol) break;
    p = eol + 1;
  }
  return false;
}

static void mount_early_partitions(void) {
  /* Mount /tmp and /run/wrappers tmpfs early so systemd inherits all local-fs.target
   * mounts active immediately without waiting ~880ms for udev coldplug netlink drain. */
  if (mkdir("/tmp", 01777) == 0 || errno == EEXIST) {
    (void)chmod("/tmp", 01777);
    if (mount("tmpfs", "/tmp", "tmpfs", MS_NOSUID | MS_NODEV, "size=150M,nr_inodes=1M,mode=1777") != 0 &&
        errno != EBUSY) {
      klog(6, "early mount /tmp skipped (%s)\n", strerror(errno));
    }
  }
  if (mkdir("/run/wrappers", 0755) == 0 || errno == EEXIST) {
    (void)chmod("/run/wrappers", 0755);
    if (mount("tmpfs", "/run/wrappers", "tmpfs", MS_NODEV, "mode=755,size=50%") != 0 &&
        errno != EBUSY) {
      klog(6, "early mount /run/wrappers skipped (%s)\n", strerror(errno));
    }
  }

  /* Resolve UFS GPT partitions directly from /sys/class/block/<dev>/uevent PARTNAME
   * so /data, /firmware, /dsp, /persist (and bind mounts) are active before systemd starts
   * without waiting ~1s for udev coldplug. Any missing partition falls back cleanly to fstab. */
  char slot[8];
  get_boot_slot_suffix(slot, sizeof(slot));
  char want_modem[32], want_dsp[32];
  snprintf(want_modem, sizeof(want_modem), "modem%s", slot);
  snprintf(want_dsp, sizeof(want_dsp), "dsp%s", slot);

  char dev_data[64] = "", dev_fw[64] = "", dev_dsp[64] = "", dev_persist[64] = "";
  DIR *dir = opendir("/sys/class/block");
  if (!dir) return;
  struct dirent *de;
  while ((de = readdir(dir)) != NULL) {
    const char *name = de->d_name;
    if ((name[0] != 's' && name[0] != 'v') || name[1] != 'd' || name[2] < 'a' || name[2] > 'f' || name[3] < '0' || name[3] > '9') {
      continue;
    }
    char partname[64];
    if (!read_uevent_partname(name, partname, sizeof(partname))) continue;
    if (strcmp(partname, "userdata") == 0) {
      snprintf(dev_data, sizeof(dev_data), "/dev/%.48s", name);
    } else if (strcmp(partname, want_modem) == 0) {
      snprintf(dev_fw, sizeof(dev_fw), "/dev/%.48s", name);
    } else if (strcmp(partname, want_dsp) == 0) {
      snprintf(dev_dsp, sizeof(dev_dsp), "/dev/%.48s", name);
    } else if (strcmp(partname, "persist") == 0) {
      snprintf(dev_persist, sizeof(dev_persist), "/dev/%.48s", name);
    }
  }
  closedir(dir);

  bool data_mounted = false;
  if (dev_data[0]) {
    (void)mkdir_p("/data", 0755);
    if (mount(dev_data, "/data", "ext4", MS_NOSUID | MS_NODEV | MS_NOATIME | MS_NODIRATIME, "discard") == 0 ||
        errno == EBUSY) {
      data_mounted = true;
    } else {
      klog(4, "early mount /data (%s) failed: %s\n", dev_data, strerror(errno));
    }
  }
  if (dev_fw[0]) {
    (void)mkdir_p("/firmware", 0755);
    if (mount(dev_fw, "/firmware", "vfat", MS_RDONLY | MS_RELATIME, NULL) != 0 && errno != EBUSY) {
      klog(4, "early mount /firmware (%s) failed: %s\n", dev_fw, strerror(errno));
    }
  }
  if (dev_dsp[0]) {
    (void)mkdir_p("/dsp", 0755);
    if (mount(dev_dsp, "/dsp", "ext4", MS_RDONLY | MS_RELATIME, NULL) != 0 && errno != EBUSY) {
      klog(4, "early mount /dsp (%s) failed: %s\n", dev_dsp, strerror(errno));
    }
  }
  if (dev_persist[0]) {
    (void)mkdir_p("/persist", 0755);
    if (mount(dev_persist, "/persist", "squashfs", MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC | MS_RELATIME, NULL) != 0 &&
        errno != EBUSY) {
      klog(4, "early mount /persist (%s) failed: %s\n", dev_persist, strerror(errno));
    }
  }

  if (data_mounted) {
    struct stat st;
    if (stat("/data/log/journal", &st) == 0 && S_ISDIR(st.st_mode)) {
      (void)mkdir_p("/var/log/journal", 0755);
      (void)mount("/data/log/journal", "/var/log/journal", NULL, MS_BIND, NULL);
    }
    if (stat("/data/tribuchet/agents", &st) == 0 && S_ISDIR(st.st_mode)) {
      (void)mkdir_p("/var/lib/tribuchet", 0755);
      (void)mount("/data/tribuchet/agents", "/var/lib/tribuchet", NULL, MS_BIND, NULL);
    }
  }
}

static void fallback_exec(const char *fallback_init, char *const argv[], const char *step, int err) {
  klog(3, "%s failed (%s), falling back to %s\n", step, strerror(err), fallback_init);
  if (etc_overlay_mounted) {
    (void)umount2("/etc", MNT_DETACH);
    (void)umount2("/run/nixos-etc-metadata", MNT_DETACH);
    etc_overlay_mounted = false;
  }
  if (kmsg_fd >= 0) {
    close(kmsg_fd);
    kmsg_fd = -1;
  }
  execv(fallback_init, argv);
  _exit(1);
}

int main(int argc, char *argv[]) {
  (void)argc;
  umask(0022);

  /* 1. Remount root read-write with discard (direct boot without initrd starts ro). */
  if (mount("none", "/", NULL, MS_REMOUNT, "discard") != 0) {
    (void)mount("none", "/", NULL, MS_REMOUNT, NULL);
  }

  /* 2. Mount early special filesystems (/dev, /dev/pts, /dev/shm, /proc, /run, /run/keys, /sys). */
  for (size_t i = 0; i < sizeof(special_mounts) / sizeof(special_mounts[0]); i++) {
    const struct special_mount *m = &special_mounts[i];
    (void)mkdir_p(m->target, 0755);
    if (mount(m->device, m->target, m->fstype, m->flags, m->data) != 0) {
      if (errno == EBUSY) {
        (void)mount(m->device, m->target, m->fstype, m->flags | MS_REMOUNT, m->data);
      }
    }
  }

  kmsg_fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);

  /* 3. Resolve $systemConfig from /proc/self/exe (/nix/store/...-nixos-system-.../init). */
  char self_path[PATH_MAX];
  ssize_t slen = readlink("/proc/self/exe", self_path, sizeof(self_path) - 1);
  if (slen <= 0) {
    klog(3, "readlink(/proc/self/exe) failed: %s\n", strerror(errno));
    _exit(1);
  }
  self_path[slen] = '\0';
  char *slash = strrchr(self_path, '/');
  if (!slash || slash == self_path) {
    klog(3, "unexpected /proc/self/exe: %s\n", self_path);
    _exit(1);
  }
  *slash = '\0';
  const char *system_config = self_path;

  char fallback_init[PATH_MAX + 16];
  if (snprintf(fallback_init, sizeof(fallback_init), "%s/init.sh", system_config) >= (int)sizeof(fallback_init)) {
    klog(3, "fallback_init path too long\n");
    _exit(1);
  }

  /* Allow instant fallback to upstream bash stage-2-init.sh via kernel cmdline. */
  if (cmdline_has_token("boot.debugtrace") || cmdline_has_token("nixpilot.stage2_sh")) {
    klog(6, "cmdline requested fallback to %s\n", fallback_init);
    if (kmsg_fd >= 0) close(kmsg_fd);
    execv(fallback_init, argv);
    _exit(1);
  }

  klog(6, "booting system configuration %s\n", system_config);

  /* 4. Bind-mount /nix/store with configured mount flags (ro,nodev,nosuid). */
  if (chown("/nix/store", 0, 30000) != 0) {
    /* Ignore on read-only rootfs */
  }
  (void)chmod("/nix/store", 01775);
  if (mount("/nix/store", "/nix/store", NULL, MS_BIND, NULL) != 0) {
    fallback_exec(fallback_init, argv, "bind /nix/store", errno);
  }
  if (mount(NULL, "/nix/store", NULL, MS_BIND | MS_REMOUNT | NIX_STORE_MOUNT_FLAGS, NULL) != 0) {
    fallback_exec(fallback_init, argv, "remount /nix/store", errno);
  }

  if (mkdir("/tmp", 01777) != 0 && errno != EEXIST) {
    fallback_exec(fallback_init, argv, "mkdir /tmp", errno);
  }
  (void)chmod("/tmp", 01777);

  /* 5. Mount /etc via erofs metadata image + clear-etc-opaque + overlayfs. */
  if (mount_etc_overlay() != 0) {
    fallback_exec(fallback_init, argv, "mount /etc overlay", errno);
  }

  /* 6. Activation snippets (0 forks, write-if-changed so warm boots write 0 bytes to sda6). */
  /* udevd */
  write_sysfs_if_exists("/proc/sys/kernel/hotplug", "\n", 1);

  /* agnosHardware */
  (void)touch_if_missing("/AGNOS", 0644);
  (void)touch_if_missing("/TICI", 0644);
  (void)write_if_changed("/VERSION", NIXPILOT_VERSION, strlen(NIXPILOT_VERSION), 0644);

  char build_buf[1024];
  int blen = snprintf(
    build_buf, sizeof(build_buf),
    "system=%s\n"
    "openpilot=%s\n"
    "version=%s\n"
    "nixpilot_rev=%s\n"
    "profile=%s\n"
    "kernel=%s\n"
    "camera=%s\n",
    system_config,
    NIXPILOT_OPENPILOT,
    NIXPILOT_VERSION,
    NIXPILOT_REV,
    NIXPILOT_PROFILE,
    NIXPILOT_KERNEL,
    NIXPILOT_CAMERA
  );
  if (blen > 0 && (size_t)blen < sizeof(build_buf)) {
    (void)write_if_changed("/BUILD", build_buf, (size_t)blen, 0644);
  }
#if !NIXPILOT_IS_SPECIALISATION
  (void)write_if_changed("/etc/nixpilot-base-system", system_config, strlen(system_config), 0644);
#endif

  /* agnosHardwareMainline */
  write_sysfs_if_exists("/sys/module/firmware_class/parameters/path", "/firmware/image", 15);
  (void)mkdir("/lib", 0755);
  (void)symlink_atomic_if_changed("/lib/firmware", MAINLINE_FIRMWARE_PATH);

  /* binsh */
  (void)mkdir("/usr", 0755);
  (void)mkdir("/usr/bin", 0755);
  if (symlink_atomic_if_changed("/usr/bin/sh", BINSH_PATH) != 0) {
    fallback_exec(fallback_init, argv, "symlink /usr/bin/sh", errno);
  }
  if (setup_bin_symlink() != 0) {
    fallback_exec(fallback_init, argv, "symlink /bin", errno);
  }

  /* modprobe */
  write_sysfs_if_exists("/proc/sys/kernel/modprobe", MODPROBE_PATH "\n", strlen(MODPROBE_PATH) + 1);

  /* usrbinenv */
  if (symlink_atomic_if_changed("/usr/bin/env", USRBINENV_PATH) != 0) {
    fallback_exec(fallback_init, argv, "symlink /usr/bin/env", errno);
  }

  /* 7. Pre-mount UFS partitions (/data, /firmware, /dsp, /persist, /tmp, binds) directly
   * so systemd inherits them mounted immediately without waiting for udev coldplug. */
  mount_early_partitions();

  /* Cache factory OLED gamma curves in panel-dwo-240x536 before DRM starts (~0.1ms)
   * so dwo_240x536_prepare() applies them pre-video-mode in ~15ms instead of 2.9s. */
  {
    int gfd = open("/persist/comma/dwo_gamma_curves", O_RDONLY | O_CLOEXEC);
    if (gfd >= 0) {
      char gbuf[1024];
      ssize_t gn = read(gfd, gbuf, sizeof(gbuf));
      close(gfd);
      if (gn > 0) {
        write_sysfs_if_exists("/sys/class/backlight/panel0-backlight/gamma_curves", gbuf, (size_t)gn);
      }
    }
  }

  /* Grant early DRM/backlight/touch/GPT-disk access before udev coldplug finishes (~300ms win for magic/UI). */
  (void)chmod("/dev/dri/card0", 0666);
  (void)chmod("/sys/class/backlight/panel0-backlight/brightness", 0666);
  (void)chmod("/sys/class/backlight/panel0-backlight/bl_power", 0666);
  (void)chmod("/dev/input/event0", 0666);
  (void)chmod("/dev/input/event1", 0666);
  if (chown("/dev/sde", 0, 6) == 0) {
    (void)chmod("/dev/sde", 0660);
  }

  /* 8. Record booted/current system symlinks in /run and exec systemd. */
  if (symlink_atomic_if_changed("/run/booted-system", system_config) != 0 ||
      symlink_atomic_if_changed("/run/current-system", system_config) != 0) {
    fallback_exec(fallback_init, argv, "symlink /run/{booted,current}-system", errno);
  }

  if (kmsg_fd >= 0) {
    close(kmsg_fd);
    kmsg_fd = -1;
  }

  execv(SYSTEMD_BIN, argv);
  kmsg_fd = open("/dev/kmsg", O_WRONLY | O_CLOEXEC);
  fallback_exec(fallback_init, argv, "execv systemd", errno);
  return 1;
}
