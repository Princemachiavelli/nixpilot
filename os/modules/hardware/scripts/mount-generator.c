/* systemd generator: mount units for the GPT partitions of the active slot, without a wait for udev.
 *
 * What= is a symlink outside /dev. systemd adds a dependency on a .device unit only for paths in /dev
 * and /sys, so these mounts start immediately. The units go to the early directory, which overrides
 * fstab. If a partition is not found, /data and /persist use their fstab entries. /firmware and /dsp
 * have none (the slot is not known at build time), so they get a unit that waits for udev. */
#define _GNU_SOURCE
#include <dirent.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

/* The test (flake/checks.nix) sets other paths. */
#ifndef CMDLINE
#define CMDLINE "/proc/cmdline"
#endif
#ifndef SYS_BLOCK
#define SYS_BLOCK "/sys/class/block"
#endif

struct part {
  const char *label;
  bool slotted;
  const char *name, *type, *options;
  char *dev;
};

static struct part parts[] = {
  {"userdata", false, "data", "ext4", "nosuid,nodev,noatime,nodiratime,discard", NULL},
  {"persist", false, "persist", "squashfs", "ro,nosuid,nodev,noexec", NULL},
  {"modem", true, "firmware", "vfat", "ro", NULL},
  {"dsp", true, "dsp", "ext4", "ro", NULL},
};
#define N_PARTS (sizeof(parts) / sizeof(parts[0]))

/* The process is short-lived: no free. */
static char *cat(const char *a, const char *b, const char *c) {
  char *s;
  if (asprintf(&s, "%s%s%s", a, b, c) < 0) exit(1);
  return s;
}

static bool read_file(const char *path, char *buf, size_t size) {
  int fd = open(path, O_RDONLY | O_CLOEXEC);
  if (fd < 0) return false;
  ssize_t n = read(fd, buf, size - 1);
  close(fd);
  buf[n > 0 ? n : 0] = '\0';
  return n > 0;
}

/* The value of KEY=: a word of the command line, or a line of uevent. NULL if there is none. */
static char *value(const char *buf, const char *key) {
  size_t len = strlen(key);
  for (const char *p = buf; *p; p += strcspn(p, " \n"), p += strspn(p, " \n")) {
    if (strncmp(p, key, len) == 0) return strndup(p + len, strcspn(p + len, " \n"));
  }
  return NULL;
}

/* The internal disks (sda to sdf), or the disks of a VM. A USB disk can have the same labels. */
static bool is_internal_partition(const char *dev) {
  return (dev[0] == 's' || dev[0] == 'v') && dev[1] == 'd' && dev[2] >= 'a' && dev[2] <= 'f' && dev[3] >= '1' &&
         dev[3] <= '9';
}

static int write_file(const char *path, const char *text) {
  FILE *f = fopen(path, "wxe");
  if (!f) return -1;
  int rc = fputs(text, f) < 0 ? -1 : 0;
  return fclose(f) != 0 ? -1 : rc;
}

static int emit(const char *dir, const struct part *p, const char *label) {
  char *what;
  if (p->dev) {
    mkdir(cat(dir, "/nixpilot-dev", ""), 0755);
    what = cat(dir, "/nixpilot-dev/", p->name);
    if (symlink(cat("/dev/", p->dev, ""), what) != 0) return -1;
  } else {
    what = cat("/dev/disk/by-partlabel/", label, "");
    /* The same limit as x-systemd.device-timeout=5s in fstab. */
    char *dropin = cat(dir, "/dev-disk-by\\x2dpartlabel-", cat(label, ".device.d", ""));
    mkdir(dropin, 0755);
    if (write_file(cat(dropin, "/50-device-timeout.conf", ""), "[Unit]\nJobRunningTimeoutSec=5s\n") != 0) return -1;
  }

  char *unit = cat(p->name, ".mount", ""), *text;
  if (asprintf(&text,
               "[Unit]\nSourcePath=/proc/cmdline\nDefaultDependencies=no\nConflicts=umount.target\n"
               "Before=local-fs.target umount.target\n\n"
               "[Mount]\nWhat=%s\nWhere=/%s\nType=%s\nOptions=%s\n",
               what, p->name, p->type, p->options) < 0 ||
      write_file(cat(dir, "/", unit), text) != 0) {
    return -1;
  }
  mkdir(cat(dir, "/local-fs.target.wants", ""), 0755);
  return symlink(cat("../", unit, ""), cat(dir, "/local-fs.target.wants/", unit));
}

int main(int argc, char *argv[]) {
  if (argc != 4) return 1;
  char buf[4096];

  char *slot = read_file(CMDLINE, buf, sizeof(buf)) ? value(buf, "androidboot.slot_suffix=") : NULL;
  if (!slot || (strcmp(slot, "_a") != 0 && strcmp(slot, "_b") != 0)) slot = "_a";

  DIR *d = opendir(SYS_BLOCK);
  if (!d) return 1;
  for (struct dirent *de; (de = readdir(d));) {
    if (!is_internal_partition(de->d_name) ||
        !read_file(cat(SYS_BLOCK "/", de->d_name, "/uevent"), buf, sizeof(buf))) {
      continue;
    }
    char *label = value(buf, "PARTNAME=");
    for (size_t i = 0; label && i < N_PARTS; i++) {
      if (!parts[i].dev && strcmp(label, cat(parts[i].label, parts[i].slotted ? slot : "", "")) == 0) {
        parts[i].dev = strdup(de->d_name);
      }
    }
  }
  closedir(d);

  int rc = 0;
  for (size_t i = 0; i < N_PARTS; i++) {
    if (!parts[i].dev && !parts[i].slotted) continue;
    if (emit(argv[2], &parts[i], cat(parts[i].label, parts[i].slotted ? slot : "", "")) != 0) {
      fprintf(stderr, "Failed to write the unit for /%s: %m\n", parts[i].name);
      rc = 1;
    }
  }
  return rc;
}
