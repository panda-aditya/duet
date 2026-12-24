# Makefile
# See https://docs.cocotb.org/en/stable/quickstart.html for more info

# work from any directory, including `make -C test`
PWD := $(CURDIR)

# defaults
SIM ?= icarus
FST ?= -fst # Use more efficient FST format
TOPLEVEL_LANG ?= verilog
SRC_DIR = $(PWD)/../src
PROJECT_SOURCES = project.v duet_core.v duet_thread.v duet_host.v

ifneq ($(GATES),yes)

# RTL simulation:
SIM_BUILD				= sim_build/rtl
VERILOG_SOURCES += $(addprefix $(SRC_DIR)/,$(PROJECT_SOURCES))

else

# Gate level simulation:
SIM_BUILD				= sim_build/gl
COMPILE_ARGS    += -DGL_TEST
COMPILE_ARGS    += -DFUNCTIONAL
COMPILE_ARGS    += -DSIM
# Cell models for the PDK in $(PDK) (ihp-sg13cmos5l or ihp-sg13g2), e.g. sg13cmos5l_stdcell.v
PDK ?= ihp-sg13cmos5l
PDK_CELL_PREFIX = $(patsubst ihp-%,%,$(PDK))
PDK_LIBS_REF = $(PDK_ROOT)/$(PDK)/libs.ref
VERILOG_SOURCES += $(PDK_LIBS_REF)/$(PDK_CELL_PREFIX)_io/verilog/$(PDK_CELL_PREFIX)_io.v
# Newer PDK versions ship the UDP (user-defined primitive) models in a separate file
VERILOG_SOURCES += $(wildcard $(PDK_LIBS_REF)/$(PDK_CELL_PREFIX)_stdcell/verilog/$(PDK_CELL_PREFIX)_udp.v)
VERILOG_SOURCES += $(PDK_LIBS_REF)/$(PDK_CELL_PREFIX)_stdcell/verilog/$(PDK_CELL_PREFIX)_stdcell.v

# this gets copied in by the GDS action workflow
VERILOG_SOURCES += $(PWD)/gate_level_netlist.v

endif

# SRAM=ihp simulates with IHP's model of the memory macro instead of the plain array.
# Gate-level netlists always contain the macro.
ifneq ($(SRAM)$(filter yes,$(GATES)),)
SIM_BUILD := $(SIM_BUILD)_sram
COMPILE_ARGS += -DDUET_SRAM_MACRO -DFUNCTIONAL
VERILOG_SOURCES += $(wildcard $(PWD)/sram_model/*.v)
endif

# Gates simulate some 30 times slower: all tests would take a day in one process, and GitHub stops a job after 6 hours.
# So this is one or two tests of each kind, unless a filter is given. All of them: GL_ALL=yes (docs/HANDOFF.md, Layout).
# Cocotb's makefile hands the filter to the shell as it stands, hence the quotes.
ifeq ($(GATES),yes)
ifeq ($(COCOTB_TEST_FILTER)$(GL_ALL),)
export COCOTB_TEST_FILTER := '\.(host_port|uart_all_roles|uart_from_outside|spi_target|spi_fast_all_roles|i2c_all_roles|onewire_device|full_transmit_queue|usb_line_full_speed|usb_data_without_room|hdlc_fast)$$'
endif
endif

# Allow sharing configuration between design and testbench via `include`:
COMPILE_ARGS 		+= -I$(SRC_DIR)

# Include the testbench sources:
VERILOG_SOURCES += $(PWD)/tb.v
TOPLEVEL = tb

# List test modules to run, separated by commas and without the .py suffix:
COCOTB_TEST_MODULES = test

# include cocotb's make rules to take care of the simulator setup
include $(shell cocotb-config --makefiles)/Makefile.sim
