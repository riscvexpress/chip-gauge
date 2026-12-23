CHIP_GAUGE_HOME:=$(CURDIR)
.DEFAULT_GOAL:=help

ifdef RVX_RELEASE_HOME
export RVX_UTIL_HOME=${RVX_RELEASE_HOME}/rvx_util
endif

include ./rvx_init.mh
-include ./rvx_config_path.mh

TOOL_DIR?=${CHIP_GAUGE_HOME}/tool
PDK_DIR?=${CHIP_GAUGE_HOME}/pdk

help:
	@echo "install: install (= install_tool tool_config)"
	@echo "setup  : setup_dev_env setup_path setup_tool setup_pdk setup_python check_python"
	@echo "tool   : install_tool check_tool TOOL_LIST=\"${TOOL_LIST}\""
	@echo "         install_<tool> check_<tool> (${TOOL_LIST}), check_dc, check_pt"
	@echo "         tool_config (yosys or dc, opensta or pt: edit ${TOOL_CONFIG_FILE})"
	@echo "pdk    : install_pdk PDK_LIST=\"${PDK_LIST}\" PDK_REV=${PDK_REV}, pdk_info, pdk_list"
	@echo "         $(addsuffix .install_pdk, ${PDK_AVAILABLE_LIST})"
	@echo "         copy_pdk PDK_SOURCE_DIR=<dir> PDK_COPY_LIST=\"${PDK_COPY_LIST}\""
	@echo "         $(addsuffix .copy_pdk, ${PDK_COPY_AVAILABLE_LIST})"

###########
## SETUP ##
###########

setup_dev_env:
ifeq ($(OS),Windows_NT)
	setx CHIP_GAUGE_HOME $(CURDIR)
else
	${PYTHON3_CMD} ${RVX_UTIL_HOME}/configure_template.py -i ./rvx_setup.sh.template -o ./rvx_setup.sh -c CURDIR=$(CURDIR)
endif

# e.g. make setup_path TOOL_DIR=/opt/chip-gauge/tool PDK_DIR=/data/pdk
setup_path:
	${PYTHON3_CMD} ${RVX_UTIL_HOME}/configure_template.py -i ./rvx_config_path.mh.template -o ./rvx_config_path.mh -c "TOOL_DIR=$(abspath ${TOOL_DIR})" "PDK_DIR=$(abspath ${PDK_DIR})"
	@cat ./rvx_config_path.mh

# if ../.. is xarvis (has share_<name>), let it share its tools/PDKs with this project:
# it runs 'make setup_path TOOL_DIR=...' or 'PDK_DIR=...' here
XARVIS_DIR?=$(abspath ${CURDIR}/../..)

# $(call share_from_xarvis,<name>,<NAME>_SHARE_DIR,<NAME>_DIR)
define share_from_xarvis
	@if { MAKEFLAGS= ${MAKE} -q -C "${XARVIS_DIR}" share_$(1) >/dev/null 2>&1; [ $$? -ne 2 ]; }; then \
	  echo "make share_$(1) in ${XARVIS_DIR}"; \
	  MAKEFLAGS= ${MAKE} --no-print-directory -C "${XARVIS_DIR}" share_$(1) "$(2)=${CURDIR}" || exit 1; \
	else \
	  echo "skipped: ${XARVIS_DIR} has no share_$(1), so ${$(3)} is used"; \
	fi
endef

setup_tool:
	$(call share_from_xarvis,tool,TOOL_SHARE_DIR,TOOL_DIR)

setup_pdk:
	$(call share_from_xarvis,pdk,PDK_SHARE_DIR,PDK_DIR)

# the open-source tools and the tool config; python (setup_python) is set up before, and the PDKs
# (install_pdk or copy_pdk) after

preinstall:

install:
	@${MAKE} --no-print-directory install_tool
	@${MAKE} --no-print-directory tool_config
	@echo "[INFO] installed: get PDKs with 'make install_pdk' or 'make copy_pdk', and edit .chip_gauge_tool_config to use dc or pt"

.PHONY: help preinstall install setup_dev_env setup_path setup_tool setup_pdk

##########
## TOOL ##
##########
# make install_<tool> and check_<tool> for each open-source tool; install_tool/check_tool do every tool in TOOL_LIST.
#   Linux x86-64, no sudo: micromamba keeps a conda-forge environment in ${TOOL_ENV_DIR}
# A commercial tool (dc, pt) is installed separately and has check_<tool> only.

TOOL_LIST?=yosys opensta cacti

install_tool: $(addprefix install_,${TOOL_LIST})

check_tool: $(addprefix check_,${TOOL_LIST})

.PHONY: install_tool check_tool

## micromamba (shared by the open-source tools) ##

MAMBA_CMD?=${TOOL_DIR}/bin/micromamba
TOOL_ENV_DIR?=${TOOL_DIR}/env
TOOL_SRC_DIR?=${TOOL_DIR}/src
MAMBA_RUN=${MAMBA_CMD} run -p ${TOOL_ENV_DIR}
MAMBA_INSTALL=${MAMBA_CMD} install -y -p ${TOOL_ENV_DIR} -c conda-forge
export MAMBA_ROOT_PREFIX?=${TOOL_DIR}/mamba

install_micromamba:
	@if [ -x "${MAMBA_CMD}" ]; then echo "${MAMBA_CMD} exists already"; else \
	  mkdir -p "${TOOL_DIR}" && \
	  curl -Ls https://micro.mamba.pm/api/micromamba/linux-64/latest | tar -xj -C "${TOOL_DIR}" bin/micromamba || exit 1; \
	fi
	@[ -d "${TOOL_ENV_DIR}/conda-meta" ] || ${MAMBA_CMD} create -y -p ${TOOL_ENV_DIR}
	@${MAMBA_CMD} --version

.PHONY: install_micromamba

## yosys (synthesis) ##

YOSYS_CMD?=${TOOL_ENV_DIR}/bin/yosys
YOSYS_PACKAGE?=yosys

install_yosys: install_micromamba
	${MAMBA_INSTALL} ${YOSYS_PACKAGE}
	@${MAKE} --no-print-directory check_yosys

check_yosys:
	@${YOSYS_CMD} -V

.PHONY: install_yosys check_yosys

## opensta (timing, power) ##
# not packaged on conda-forge: built from source with CUDD, by the conda-forge toolchain
# (the distribution's may be too old, e.g. bison 3.0.4 and gcc 8.5 of RHEL 8)

STA_CMD?=${TOOL_ENV_DIR}/bin/sta
OPENSTA_BUILD_PACKAGE_LIST?=make cmake swig bison flex "tk=8.6" "eigen=3.4" fmt zlib autoconf automake libtool cxx-compiler c-compiler
CUDD_VERSION?=3.0.0
OPENSTA_VERSION?=master

install_opensta: install_micromamba
	${MAMBA_INSTALL} ${OPENSTA_BUILD_PACKAGE_LIST}
	@mkdir -p ${TOOL_SRC_DIR}
	@[ -d ${TOOL_SRC_DIR}/cudd ] || git clone https://github.com/cuddorg/cudd.git ${TOOL_SRC_DIR}/cudd
	cd ${TOOL_SRC_DIR}/cudd && git checkout ${CUDD_VERSION} && \
	touch aclocal.m4 && touch configure config.h.in Makefile.in && \
	${MAMBA_RUN} sh -c './configure --prefix="$$CONDA_PREFIX" && make -j && make install'
	@[ -d ${TOOL_SRC_DIR}/OpenSTA ] || git clone https://github.com/parallaxsw/OpenSTA.git ${TOOL_SRC_DIR}/OpenSTA
	cd ${TOOL_SRC_DIR}/OpenSTA && git checkout ${OPENSTA_VERSION}
	${MAMBA_RUN} sh -c 'cmake -S ${TOOL_SRC_DIR}/OpenSTA -B ${TOOL_SRC_DIR}/OpenSTA/build \
	  -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$$CONDA_PREFIX" -DCMAKE_PREFIX_PATH="$$CONDA_PREFIX" \
	  -DCUDD_DIR="$$CONDA_PREFIX" -DTCL_LIBRARY="$$CONDA_PREFIX/lib/libtcl8.6.so" \
	  -DCMAKE_INSTALL_RPATH="$$CONDA_PREFIX/lib" && \
	  cmake --build ${TOOL_SRC_DIR}/OpenSTA/build -j && cmake --install ${TOOL_SRC_DIR}/OpenSTA/build'
	@${MAKE} --no-print-directory check_opensta

check_opensta:
	@${STA_CMD} -version

.PHONY: install_opensta check_opensta

## cacti (CACTI 7.0, SRAM and cache models) ##
# built from source by the conda-forge toolchain; it reads tech_params/*.dat from where it runs, so the
# source is patched to read them from ${TOOL_SRC_DIR}/cacti, and cacti may run anywhere

CACTI_CMD?=${TOOL_ENV_DIR}/bin/cacti
CACTI_BUILD_PACKAGE_LIST?=make cxx-compiler
CACTI_VERSION?=master

install_cacti: install_micromamba
	${MAMBA_INSTALL} ${CACTI_BUILD_PACKAGE_LIST}
	@mkdir -p ${TOOL_SRC_DIR}
	@[ -d ${TOOL_SRC_DIR}/cacti ] || git clone https://github.com/HewlettPackard/cacti.git ${TOOL_SRC_DIR}/cacti
	cd ${TOOL_SRC_DIR}/cacti && git checkout -- . && git checkout ${CACTI_VERSION} && \
	sed -i 's|"tech_params/|"${TOOL_SRC_DIR}/cacti/tech_params/|; s|"contention.dat"|"${TOOL_SRC_DIR}/cacti/contention.dat"|' *.cc && \
	rm -rf obj_opt && ${MAMBA_RUN} make opt -j
	cp -f ${TOOL_SRC_DIR}/cacti/cacti ${CACTI_CMD}
	@${MAKE} --no-print-directory check_cacti

# no version option: the example cache of the source
check_cacti:
	@${CACTI_CMD} -infile ${TOOL_SRC_DIR}/cacti/cache.cfg | grep -E "CACTI \(version|Access time \(ns\)" | head -2 | sed "s/-*//g"

.PHONY: install_cacti check_cacti

## tool_config ##
# the tools of the imp directories, as .rvx_tool_config of RVX: see env/tool_config.py

TOOL_CONFIG_FILE=${CHIP_GAUGE_HOME}/.chip_gauge_tool_config
TOOL_CONFIG_CMD=${PYTHON3_CMD} ${CHIP_GAUGE_HOME}/env/tool_config.py -file ${TOOL_CONFIG_FILE}

tool_config:
	@${TOOL_CONFIG_CMD} -op show

.PHONY: tool_config

## dc (Synopsys Design Compiler, synthesis) ##
# installed separately, so check only: dc_path of tool_config

# read only when used: python may not be set up yet
override DC_CMD=$(shell ${TOOL_CONFIG_CMD} -op get -key dc_path)

check_dc:
	@test -n "${DC_CMD}" || { echo "[FAIL] dc_shell is NOT found: add it to PATH, or give dc_path of ${TOOL_CONFIG_FILE}"; exit 1; }
	@${DC_CMD} -version

.PHONY: check_dc

## pt (Synopsys PrimeTime and PrimePower, timing and power) ##
# installed separately, so check only: pt_path of tool_config

override PT_CMD=$(shell ${TOOL_CONFIG_CMD} -op get -key pt_path)

check_pt:
	@test -n "${PT_CMD}" || { echo "[FAIL] pt_shell is NOT found: add it to PATH, or give pt_path of ${TOOL_CONFIG_FILE}"; exit 1; }
	@${PT_CMD} -version

.PHONY: check_pt

#########
## PDK ##
#########
# pdk_download.py: each PDK is a platform directory of OpenROAD-flow-scripts (liberty, lef, ...),
# in ${PDK_DIR}/<name>

PDK_AVAILABLE_LIST=nangate45 sky130hd sky130hs gf180 asap7  # = PDK_INFO of pdk_download.py
PDK_LIST?=nangate45 sky130hd asap7
PDK_REV?=master

install_pdk:
	${PYTHON3_CMD} ./pdk_download.py -pdk ${PDK_DIR} -i ${PDK_LIST} -rev ${PDK_REV}

$(addsuffix .install_pdk, ${PDK_AVAILABLE_LIST}):%.install_pdk:
	@${MAKE} --no-print-directory install_pdk PDK_LIST=$(*)

.PHONY: $(addsuffix .install_pdk, ${PDK_AVAILABLE_LIST})

## private PDKs ##
# pdk_copy.py: under an NDA, so the files of <pdk_info> in imp_class/<name>/*.xml are searched in PDK_SOURCE_DIR and copied

PDK_COPY_AVAILABLE_LIST=$(sort $(patsubst ${CHIP_GAUGE_HOME}/imp_class/%/,%,$(dir $(shell grep -l "<pdk_info>" $$(grep -L "<access>public</access>" ${CHIP_GAUGE_HOME}/imp_class/*/*.xml)))))
PDK_COPY_LIST?=${PDK_COPY_AVAILABLE_LIST}

# e.g. make copy_pdk PDK_SOURCE_DIR=<dir that has the original PDKs>
copy_pdk:
	@[ -n "${PDK_SOURCE_DIR}" ] || { echo "[FAIL] PDK_SOURCE_DIR is required: make copy_pdk PDK_SOURCE_DIR=<dir of the original PDKs>"; exit 1; }
	${PYTHON3_CMD} ./pdk_copy.py -pdk ${PDK_DIR} -src ${PDK_SOURCE_DIR} -i ${PDK_COPY_LIST}

$(addsuffix .copy_pdk, ${PDK_COPY_AVAILABLE_LIST}):%.copy_pdk:
	@${MAKE} --no-print-directory copy_pdk PDK_COPY_LIST=$(*)

.PHONY: copy_pdk $(addsuffix .copy_pdk, ${PDK_COPY_AVAILABLE_LIST})

pdk_info:
	@${PYTHON3_CMD} ./pdk_download.py -list
	@echo "private (copy_pdk): ${PDK_COPY_AVAILABLE_LIST}"

pdk_list:
	@ls ${PDK_DIR}

.PHONY: install_pdk pdk_info pdk_list
