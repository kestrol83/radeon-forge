PREFIX ?= /usr
DESTDIR ?=
CC ?= gcc
CFLAGS ?= -O2 -Wall -Wextra

LIBDIR = $(DESTDIR)$(PREFIX)/lib/radeon-forge
BINDIR = $(DESTDIR)$(PREFIX)/bin
APPDIR = $(DESTDIR)$(PREFIX)/share/applications
ICONDIR = $(DESTDIR)$(PREFIX)/share/icons/hicolor/scalable/apps
POLKITDIR = $(DESTDIR)$(PREFIX)/share/polkit-1/actions
DOCDIR = $(DESTDIR)$(PREFIX)/share/doc/radeon-forge

.PHONY: all build install clean

all: build

build: native/gpu_stress

native/gpu_stress: native/gpu_stress.c
	$(CC) $(CFLAGS) native/gpu_stress.c -o native/gpu_stress -lEGL -lGLESv2 -lm

install: build
	install -d "$(LIBDIR)/radeon_forge/ui" "$(BINDIR)" "$(APPDIR)" "$(ICONDIR)" "$(POLKITDIR)" "$(DOCDIR)"
	install -m 755 native/gpu_stress "$(LIBDIR)/gpu_stress"
	install -m 644 radeon_forge/*.py "$(LIBDIR)/radeon_forge/"
	install -m 755 radeon_forge/root_worker.py "$(LIBDIR)/radeon_forge/root_worker.py"
	install -m 644 radeon_forge/ui/*.py "$(LIBDIR)/radeon_forge/ui/"
	install -m 644 radeon_forge/ui/theme.css "$(LIBDIR)/radeon_forge/ui/theme.css"
	install -m 755 packaging/radeon-forge-bin "$(BINDIR)/radeon-forge"
	install -m 755 packaging/radeon-forge-worker "$(LIBDIR)/radeon-forge-worker"
	install -m 644 packaging/radeon-forge.desktop "$(APPDIR)/radeon-forge.desktop"
	install -m 644 assets/radeon-forge.svg "$(ICONDIR)/radeon-forge.svg"
	install -m 644 packaging/polkit/org.cachyos.radeonforge.policy "$(POLKITDIR)/org.cachyos.radeonforge.policy"
	install -m 644 README.md LICENSE "$(DOCDIR)/"

clean:
	rm -f native/gpu_stress
