CONFIG ?= config.default
-include $(CONFIG)

# clean/distclean need no external tools, everything else does
ifeq ($(filter clean distclean,$(MAKECMDGOALS)),)
ifeq ($(wildcard $(CONFIG)),)
$(error $(CONFIG) not found -- run 'cp config.default.template $(CONFIG)' and edit it)
endif
endif

# Everything the build and the checks write goes in here.
BUILD     ?= build

OUT       ?= engine
CRT       ?= $(BUILD)/$(OUT).crt
CART_NAME ?= Rasterfahndung

# The development cartridge, built from the same sources with the debug switches on.
# -DDEVELOP=1 is the raster overrun check on its own; -DDEBUG=1 adds the border timing bands and a
# text mode display, which is useful for the raster budget but useless for judging rendering -- so
# override to get one without the other, e.g. make dev DEV_FLAGS=-DDEVELOP=1.
DEV_CRT   := $(BUILD)/$(OUT)-dev.crt
DEV_OBJ   := $(BUILD)/$(OUT)-dev.obj
DEV_FLAGS ?= -DDEVELOP=1 -DDEBUG=1

MKCART    ?= tools/mkcart.py
REGRESS   ?= tools/regress.sh
X64SC     ?= x64sc
REGRESS_OUT ?= $(BUILD)/regress

# The other checks, see 'make test' and the targets below it.
BUDGET      ?= tools/budget.sh
BUDGET_OUT  ?= $(BUILD)/budget
DIFFTEST    ?= tools/difftest.sh
DIFFTEST_OUT ?= $(BUILD)/difftest
DIFF_REF    ?= HEAD
CARTBOOT    ?= tools/cartboot.py
AREA        ?= demo
AREA_FILES  := map.bin colors.bin screen.bin pixels.bin ground.bin area.acme placed.acme

# EAPI is not redistributed here.
# Fetch its sources at a pinned revision and assemble them with the acme we already depend on.
# Section references are to the EasyFlash Programmer's Guide;
# 5.1 asks for the Am29F040 build in particular, because that is the chip emulators implement.
EAPI_DIR  ?= $(BUILD)/eapi
EAPI      ?= $(EAPI_DIR)/eapi-am29f040-14
EAPI_REV  ?= 9c787d3b94697d247342a6146f2e27d69cf916e6
EAPI_URL  ?= https://raw.githubusercontent.com/luigidifraia/easyflash/$(EAPI_REV)/EasySDK/eapi
EAPI_SRC  := $(EAPI_DIR)/eapi-am29f040.s $(EAPI_DIR)/eapi_defs.s

# acme resolves !source and !bin against the working directory, not the including file, so every build runs from
# here: the sources say src/... and the data files sit where they are.
ENGINE_ACME := src/engine.acme
ENGINE_OBJ  := $(BUILD)/engine.obj
EFBOOT_ACME := src/easyflash.acme
EFBOOT_BIN  := $(BUILD)/efboot.bin

# Symbols for VICE's monitor: load with `ll "build/labels.vice"`.
# ACME_LABELS is acme's own symbol list format, which the monitor cannot read.
VICE_LABELS := $(BUILD)/labels.vice
ACME_LABELS := $(BUILD)/labels.l
LABEL_FLAGS := --vicelabels $(VICE_LABELS) --symbollist $(ACME_LABELS)

# Everything the sources pull in via !source and !bin.
# The two binaries have separate source lists so that editing one does not rebuild the other.
LIB_SRC     := $(sort $(wildcard src/lib/*.acme))
ENGINE_SRC  := $(sort $(filter-out $(EFBOOT_ACME),$(wildcard src/*.acme)) $(wildcard src/test/*.acme)) $(LIB_SRC)
ENGINE_DATA := $(sort $(wildcard *.bin) \
                     $(wildcard snd/*.bin) $(wildcard spr/*.raw) area.acme placed.acme types.acme $(wildcard spr/*.acme))

# Memory the engine builds at runtime, so it does not have to travel in the cartridge:
# BITMAP ($c000-$dfff) and SCREEN ($e000-$e3ff), both filled by init_screen.
# Keep in sync with src/lib/mem.acme.
CART_SKIP ?= 0xc000:0xe400

# use 'make Q=' to get a verbose output of all commands
Q ?= @

# never leave a half-written file behind:
# make would treat it as up to date
.DELETE_ON_ERROR:

.PHONY: all clean distclean run run-dev dev regress test check-assets cartboot budget difftest check-vsptest vsptest

all: $(CRT)

$(sort $(BUILD) $(EAPI_DIR)):
	$(Q)$(MKDIR) -p $@

$(EAPI_SRC): | $(EAPI_DIR)
	@echo '===> FETCH $(@F)'
	$(Q)$(WGET) -q $(EAPI_URL)/$(@F) -O $@

# acme resolves !source against the working directory, so build this in place
$(EAPI): $(EAPI_SRC)
	@echo '===> ACME $(@F)'
	$(Q)cd $(EAPI_DIR) && $(ACME) -o $(@F) eapi-am29f040.s

$(ENGINE_OBJ): $(ENGINE_ACME) $(ENGINE_SRC) $(ENGINE_DATA) | $(BUILD)
	@echo '===> ACME $<'
	$(Q)$(ACME) -f cbm -DSYSTEM=64 $(LABEL_FLAGS) -o $@ $<

$(EFBOOT_BIN): $(EFBOOT_ACME) $(LIB_SRC) | $(BUILD)
	@echo '===> ACME $<'
	$(Q)$(ACME) -f plain -o $@ $<

# Both cartridges are packed the same way: $1 is the engine object, $2 the .crt to write.
mkcart = $(PYTHON) $(MKCART) --engine $(1) --boot $(EFBOOT_BIN) \
             --eapi $(EAPI) --name "$(CART_NAME)" $(if $(Q),,-v) \
             $(foreach r,$(CART_SKIP),--skip $(r)) -o $(2)

$(CRT): $(ENGINE_OBJ) $(EFBOOT_BIN) $(EAPI) $(MKCART)
	@echo '===> MKCART $@'
	$(Q)$(call mkcart,$(ENGINE_OBJ),$@)

# Headless autopilot run; see tools/regress.sh and src/test/autopilot.acme.
# Pass a previously captured directory to also diff rendering:
#   make regress REGRESS_REF=regress-before
regress:
	@echo '===> REGRESS'
	$(Q)X64SC='$(X64SC)' ACME_BIN='$(ACME)' $(REGRESS) $(REGRESS_OUT) $(REGRESS_REF)

# What CI runs, and what to run before a commit: about half a minute.
# budget and difftest are the slow, thorough ones; run them after touching the copy, scroll or raster code.
test: check-assets cartboot regress

# The checked-in .bin files, area.acme and spr/ must be exactly what is exported from assets/, or an edit to one
# of the two has not reached the other; c64area check validates every tileset and area on top.
# c64sprite check does both for the sprite sets and their files in spr/, c64actor check for the actor types.
check-assets:
	@echo '===> CHECK assets'
	$(Q)$(PYTHON) tools/c64area.py check
	$(Q)$(PYTHON) tools/c64sprite.py check
	$(Q)$(PYTHON) tools/c64actor.py check
	$(Q)tmp=$$(mktemp -d) && $(PYTHON) tools/c64area.py export -o $$tmp $(AREA) > /dev/null && \
	    for f in $(AREA_FILES); do cmp $$tmp/$$f $$f || { echo "$$f is not the export of $(AREA)"; rm -rf $$tmp; exit 1; }; done; \
	    rm -rf $$tmp

# The cartridge boots under x64, the emulator that shows boot-state bugs; see tools/cartboot.py.
cartboot: $(CRT)
	@echo '===> CARTBOOT $<'
	$(Q)$(PYTHON) $(CARTBOOT) --x64 $(X64) $(CRT)

# The raster line the worst frame finishes on, over all four diagonals; fails past the overrun limit.
# A couple of minutes on a few cores: it runs one emulator per threshold.  See tools/budget.sh.
budget:
	@echo '===> BUDGET'
	$(Q)X64SC='$(X64SC)' ACME_BIN='$(ACME)' $(BUDGET) $(BUDGET_OUT)

# Rendering after long diagonal runs, against another tree or revision:
#   make difftest DIFF_REF=HEAD~3
difftest:
	@echo '===> DIFFTEST against $(DIFF_REF)'
	$(Q)X64SC='$(X64SC)' ACME_BIN='$(ACME)' $(DIFFTEST) $(DIFF_REF) $(DIFFTEST_OUT)

# A program of its own for a real C64: does it have the VSP bug, which corrupts RAM when the engine scrolls sideways?
VSPTEST_ACME := src/test/vsptest.acme
VSPTEST_PRG  := $(BUILD)/vsptest.prg

vsptest: $(VSPTEST_PRG)

$(VSPTEST_PRG): $(VSPTEST_ACME) | $(BUILD)
	@echo '===> ACME $<'
	$(Q)$(ACME) -f cbm -o $@ $<

# ... and does it find the bug where VICE emulates it, and only there?
check-vsptest: $(VSPTEST_PRG)
	@echo '===> CHECK $<'
	$(Q)$(PYTHON) tools/vsptest.py --x64sc $(X64SC) $<

# Leaves the fetched EAPI alone, so that the next build needs no network; distclean takes it as well.
clean:
	@echo '===> CLEAN'
	$(Q)rm -f $(CRT) $(ENGINE_OBJ) $(DEV_CRT) $(DEV_OBJ) $(EFBOOT_BIN) $(VSPTEST_PRG) $(ACME_LABELS) $(VICE_LABELS)
	$(Q)rm -rf $(REGRESS_OUT) $(BUDGET_OUT) $(DIFFTEST_OUT)

distclean: clean
	@echo '===> DISTCLEAN'
	$(Q)rm -rf $(EAPI_DIR)
	$(Q)rmdir $(BUILD) 2> /dev/null || true

# +easyflashcrtwrite matters:
# VICE writes the cartridge image back on exit by default, which rewrites the CRT name and (with its optimizer) drops
# every unused bank -- quietly replacing the build artifact with a 4 bank image.
run: $(CRT)
	@echo '===> RUN $<'
	$(Q)$(X64) +easyflashcrtwrite -cartcrt $(CRT)

# The development cartridge goes through the same boot stub and mkcart as the release one, so what
# it exercises is what ships.  Its own .crt, so it cannot be mistaken for the release artifact, and
# phony because make cannot see DEV_FLAGS change between runs.
dev: $(EFBOOT_BIN) $(EAPI) $(MKCART)
	@echo '===> ACME $(ENGINE_ACME) $(DEV_FLAGS)'
	$(Q)$(ACME) -f cbm -DSYSTEM=64 $(DEV_FLAGS) $(LABEL_FLAGS) -o $(DEV_OBJ) $(ENGINE_ACME)
	@echo '===> MKCART $(DEV_CRT)'
	$(Q)$(call mkcart,$(DEV_OBJ),$(DEV_CRT))

run-dev: dev
	@echo '===> RUN $(DEV_CRT)'
	$(Q)$(X64) +easyflashcrtwrite -cartcrt $(DEV_CRT)
