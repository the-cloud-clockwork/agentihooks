FROM ghcr.io/actions/actions-runner:2.338.2 AS runner

FROM docker:29.9.0-dind AS drop-disk
RUN apk add --no-cache gcc linux-headers musl-dev
COPY <<'SOURCE' /drop-disk.c
#include <fcntl.h>
#include <linux/ext4.h>
#include <stdio.h>
#include <sys/ioctl.h>
#include <sys/stat.h>

int main(int argc, char **argv) {
  __u32 flags = EXT4_GOING_FLAGS_NOLOGFLUSH;
  struct stat device, root;
  int fd;

  if (argc != 3) {
    fprintf(stderr, "usage: drop-disk DEVICE MOUNT\n");
    return 2;
  }
  fd = open(argv[2], O_RDONLY | O_DIRECTORY);
  if (fd < 0 || fstat(fd, &root) || stat(argv[1], &device)) {
    perror("drop-disk");
    return 1;
  }
  /* On any other file system this call would stop the box. */
  if (!S_ISBLK(device.st_mode) || device.st_rdev != root.st_dev) {
    fprintf(stderr, "drop-disk: %s is not on %s\n", argv[2], argv[1]);
    return 1;
  }
  if (ioctl(fd, EXT4_IOC_SHUTDOWN, &flags)) {
    perror("drop-disk");
    return 1;
  }
  return 0;
}
SOURCE
RUN gcc -Wall -Wextra -Werror -Os -s -o /drop-disk /drop-disk.c

# Docker's daemon of the same release that mounts the layers of its classic image store volatile, so an
# unmount saves nothing (docs/reference/ci-docker.md). A patch that no longer applies ends this build.
FROM golang:1.26.9-trixie AS dockerd
COPY <<'PATCH' /overlay-volatile.patch
diff --git a/daemon/graphdriver/overlay2/overlay.go b/daemon/graphdriver/overlay2/overlay.go
index d98b619..468fa0f 100644
--- a/daemon/graphdriver/overlay2/overlay.go
+++ b/daemon/graphdriver/overlay2/overlay.go
@@ -561,11 +561,18 @@ func (d *Driver) Get(id, mountLabel string) (_ string, retErr error) {
 		return "", err
 	}
 
+	// The kernel refuses to mount a layer again while the marker of its last volatile mount is there.
+	if !readonly {
+		if err := os.RemoveAll(path.Join(workDir, workDirName, "incompat", "volatile")); err != nil {
+			return "", err
+		}
+	}
+
 	var opts string
 	if readonly {
 		opts = indexOff + userxattr + "lowerdir=" + diffDir + ":" + strings.Join(absLowers, ":")
 	} else {
-		opts = indexOff + userxattr + "lowerdir=" + strings.Join(absLowers, ":") + ",upperdir=" + diffDir + ",workdir=" + workDir
+		opts = "volatile," + indexOff + userxattr + "lowerdir=" + strings.Join(absLowers, ":") + ",upperdir=" + diffDir + ",workdir=" + workDir
 	}
 
 	mountData := label.FormatMountLabel(opts, mountLabel)
@@ -587,7 +594,7 @@ func (d *Driver) Get(id, mountLabel string) (_ string, retErr error) {
 		if readonly {
 			opts = indexOff + userxattr + "lowerdir=" + path.Join(id, diffDirName) + ":" + string(lowers)
 		} else {
-			opts = indexOff + userxattr + "lowerdir=" + string(lowers) + ",upperdir=" + path.Join(id, diffDirName) + ",workdir=" + path.Join(id, workDirName)
+			opts = "volatile," + indexOff + userxattr + "lowerdir=" + string(lowers) + ",upperdir=" + path.Join(id, diffDirName) + ",workdir=" + path.Join(id, workDirName)
 		}
 		mountData = label.FormatMountLabel(opts, mountLabel)
 		if len(mountData) > pageSize-1 {
PATCH
RUN git clone -q --depth 1 --branch docker-v29.9.0 https://github.com/moby/moby.git /moby
WORKDIR /moby
RUN grep -qx "ARG GO_VERSION=$(go env GOVERSION | sed s/^go//)" Dockerfile
RUN git rev-parse HEAD && git apply -v /overlay-volatile.patch
RUN VERSION=29.9.0 DOCKER_GITCOMMIT="$(git rev-parse --short=7 HEAD)-volatile" DOCKER_STATIC=1 \
      PLATFORM="Docker Engine - Community" hack/make.sh binary-daemon

FROM docker:29.9.0-dind
RUN apk add --no-cache coreutils-env e2fsprogs losetup
COPY --from=drop-disk /drop-disk /usr/local/bin/drop-disk
COPY --from=dockerd /moby/bundles/binary-daemon/dockerd /usr/local/libexec/volatile/dockerd
RUN shipped=$(dockerd --version) && ours=$(/usr/local/libexec/volatile/dockerd --version) && \
    echo "$shipped; $ours" && [ "$ours" = "$shipped-volatile" ]
COPY --from=runner /home/runner/externals /home/runner/externals
COPY --chmod=0755 <<'SCRIPT' /usr/local/bin/own-disk.sh
#!/bin/sh
set -eu
own_disk() {
  [ "${DOCKER_OWN_DISK:-}" != 1 ] || return 0
  for node in ${DOCKER_OWN_DISK_NODES:-}; do
    [ "$node" != "${NODE_NAME:-}" ] || return 0
  done
  return 1
}
own_disk || exec dockerd-entrypoint.sh "$@"
root=/var/lib/docker
for arg in "$@"; do
  case "$arg" in --data-root=*) root=${arg#--data-root=} ;; esac
done
mkdir -p "$root"
disk=$root/disk.img
boot=$(cat /proc/sys/kernel/random/boot_id)
# The disk has no journal: one that lived through a power cut is never mounted again.
if [ "$(cat "$root/disk.boot" 2>/dev/null || true)" != "$boot" ]; then
  : > "$disk"
  truncate -s "${DOCKER_DISK_SIZE:-100G}" "$disk"
  mke2fs -q -F -t ext4 -m 0 -b 4096 -g 4096 -i 32768 -O ^has_journal -E lazy_itable_init=1,nodiscard "$disk"
  echo "$boot" > "$root/disk.boot"
fi
# A pod's /dev holds only the loop devices the box had when the pod started.
for n in $(seq 0 255); do
  [ -b "/dev/loop$n" ] || mknod -m 660 "/dev/loop$n" b 7 "$n"
done
# Direct I/O: a buffered loop device keeps Docker's data in memory twice, both times on the
# sidecar's account, and got it killed for memory (docs/reference/ci-docker.md).
loop=$(losetup --find --show --direct-io=on --sector-size 4096 "$disk")
trap 'losetup -d "$loop"' EXIT
[ "$(cat "/sys/block/${loop##*/}/loop/dio")" = 1 ] || {
  echo "$loop has no direct I/O to $disk" >&2
  exit 1
}
# The mount hides this file, and the end of the sidecar empties it.
exec 9< "$root/disk.boot"
mount -t ext4 -o "${DOCKER_DISK_MOUNT_OPTIONS:-noatime,nobarrier,noauto_da_alloc,noinit_itable,discard}" "$loop" "$root"
# In use, the device is only marked: the kernel frees it when the pod's mount is gone.
losetup -d "$loop"
trap - EXIT
[ "${DOCKER_OVERLAY_VOLATILE:-}" != 1 ] || export PATH="/usr/local/libexec/volatile:$PATH"
[ "${DOCKER_DISK_DROP:-1}" = 1 ] || exec dockerd-entrypoint.sh "$@" 9<&-
# Nobody reads the disk after this. Shut down, it takes no more writes, so the unmount at the
# end of the sidecar drops what is not saved; the empty boot file makes the next start format it.
drop() {
  : > /proc/self/fd/9
  drop-disk "$loop" "$root" || {
    kill -TERM "$!"
    return 0
  }
  kill -KILL "$!"
  exit 0
}
trap drop TERM INT
trap 'kill -HUP "$!"' HUP
trap 'kill -USR1 "$!"' USR1
# A shell starts a background command with SIGINT and SIGQUIT ignored, and Docker's
# containers would inherit that. docker-init is not process 1 here, so it asks for the orphans.
env --default-signal=INT,QUIT TINI_SUBREAPER=1 dockerd-entrypoint.sh "$@" 9<&- &
while :; do
  code=0
  wait "$!" || code=$?
  # A signal interrupts the wait while Docker still runs.
  kill -0 "$!" 2>/dev/null || exit "$code"
done
SCRIPT
ENTRYPOINT ["own-disk.sh"]
