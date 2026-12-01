# -*- coding: utf-8 -*-
# Copyright: Contributors to the community.cassandra collection
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)

# The files cassandra_config finds with the same settings as the role's, written another way, written in place (their
# owner, mode, links and SELinux context kept): the role's header line ("Managed by Ansible ...: change the role
# variables, not this file") added when it is all they lack, the rest of the file byte for byte; else the role's
# text whole (comments and layout). Run on the node with its Python (python -c, a JSON request on stdin, a JSON
# answer on stdout). Python 2.7 and 3.6+.
#   request: [{path, header, mark, sha1} or {path, text, sha1, backup}]: header, the line to add (no line end);
#       mark, the text that says a file has one already; text, the role's file; sha1, the file's content as the
#       role compared it (another one now: left as it is); backup, true: the file kept first, as the template module
#       keeps it (<file>.<pid>.<date>@<time>~)
#   answer: {path: {status, before, after, error, backup}}: status added (written: the header, or the text),
#       present (it has the header), changed (not what was compared), link (not followed), missing, failed (not
#       written: error, e.g. the disk full; the file put back as it was), cut (not written and not put back:
#       error); before and after, the sha1 of the file before and after; backup, the copy kept
#   or, to find the files that need it (nothing written): {"find": [{path, mark, ...}]} -> [the items of the files
#       without the mark (missing or unreadable ones left out), each with its sha1]

from __future__ import (absolute_import, division, print_function)
__metaclass__ = type

import hashlib
import json
import os
import shutil
import sys
import time

BOM = b"\xef\xbb\xbf"
# a first line that must stay first: an interpreter line, an XML declaration
FIRST = (b"#!", b"<?xml")


def with_header(data, header):
    """data, header (bytes) -> data with header on a line of its own, first (after a UTF-8 BOM), or after a first
    line that must stay first; the line end of the file's first line (CRLF or LF); the rest byte for byte."""
    bom = BOM if data.startswith(BOM) else b""
    body = data[len(bom):]
    end = body.find(b"\n")
    newline = b"\r\n" if end > 0 and body[end - 1:end] == b"\r" else b"\n"
    if body.startswith(FIRST):
        if end < 0:  # (that line alone, with no line end)
            return bom + body + newline + header + newline
        return bom + body[:end + 1] + header + newline + body[end + 1:]
    return bom + header + newline + body


def sha1(data):
    return hashlib.sha1(data).hexdigest()


def add(item):
    path = item["path"]
    if os.path.islink(path):
        return {"status": "link"}
    try:
        with open(path, "rb") as f:
            data = f.read()
    except (IOError, OSError):
        return {"status": "missing"}
    before = sha1(data)
    if "text" not in item and item["mark"].encode("utf-8") in data:
        return {"status": "present", "before": before, "after": before}
    if before != item["sha1"]:
        return {"status": "changed", "before": before, "after": before}
    done = {"status": "added", "before": before}
    if "text" in item:
        new = item["text"].encode("utf-8")
        if item.get("backup"):
            done["backup"] = "%s.%s.%s" % (path, os.getpid(), time.strftime("%Y-%m-%d@%H:%M:%S~", time.localtime()))
            try:
                shutil.copy2(path, done["backup"])
            except (IOError, OSError) as e:
                if os.path.exists(done["backup"]):
                    os.remove(done["backup"])
                return {"status": "failed", "before": before, "after": before, "error": error(e)}
    else:
        new = with_header(data, item["header"].encode("utf-8"))
    # in place: the same file, its owner, mode and context; when it cannot be written whole (the disk full), put
    # back as it was
    try:
        fd = os.open(path, os.O_WRONLY)
    except OSError as e:  # (read only: a read-only file system, an immutable file)
        return dict(done, status="failed", after=before, error=error(e))
    try:
        try:
            write(fd, new)
        except OSError as e:
            try:
                write(fd, data)
            except OSError:
                return dict(done, status="cut", after="", error=error(e))
            return dict(done, status="failed", after=before, error=error(e))
    finally:
        os.close(fd)
    return dict(done, after=sha1(new))


def write(fd, data):
    """The file open as fd holds data and nothing else, on disk."""
    os.lseek(fd, 0, os.SEEK_SET)
    while data:
        data = data[os.write(fd, data):]
    os.ftruncate(fd, os.lseek(fd, 0, os.SEEK_CUR))
    os.fsync(fd)


def error(e):
    """The reason an OSError gives (no file text): "No space left on device"."""
    return e.strerror or str(e)


def find(items):
    out = []
    for item in items:
        try:
            with open(item["path"], "rb") as f:
                data = f.read()
        except (IOError, OSError):
            continue
        if item["mark"].encode("utf-8") not in data:
            out.append(dict(item, sha1=sha1(data)))
    return out


def main():
    request = json.loads(sys.stdin.read())
    if isinstance(request, dict):
        sys.stdout.write(json.dumps(find(request["find"])))
    else:
        sys.stdout.write(json.dumps(dict((item["path"], add(item)) for item in request)))


if __name__ == "__main__":
    main()
