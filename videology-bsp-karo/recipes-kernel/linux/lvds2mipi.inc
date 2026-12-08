LICENSE = "GPL-2.0-or-later"
LIC_FILES_CHKSUM = "file://LICENSE;md5=b234ee4d69f5fce4486a80fdaf4a4263"

SRC_URI = "git://github.com/VideologyInc/kernel-module-crosslink.git;branch=master;protocol=https"

# Latest updates of detect_cameras_live.py for go2rtc.
SRCREV = "737ccd2cdcd76b40e97afa75cab24d8eb91e5e6f" 
# Latest ZoomBlock settings and dual-ZoomBlock fixes for go2RTC.

# "e272647454a033111debcd8e9e3aa3adcdc3d83c"

S = "${WORKDIR}/git"

PV = "0.20.18"

