# gate-level simulation that records the switching activity between two signals of the testbench,
# or from time 0 if POWER_START_SIGNAL is empty
# POWER_START_DELAY: ns to skip after the start, POWER_DURATION: ns to record at most (no limit if it is empty)
# POWER_SCOPE, POWER_*_SIGNAL, POWER_START_DELAY, POWER_DURATION, POWER_SAIF_FILE: given by Makefile.imp_pdk.template
set pack_assert_off { std_logic_arith numeric_std }

if { [info exists env(POWER_START_SIGNAL)] && $env(POWER_START_SIGNAL) ne "" } {
  stop -create -name power_start -condition [format {[value %s] == 1} $env(POWER_START_SIGNAL)] -delbreak 1
  run
}
if { [info exists env(POWER_START_DELAY)] && $env(POWER_START_DELAY) > 0 } {
  run $env(POWER_START_DELAY) ns
}
puts "<POWER:INFO> start @ [time ns]"
dumpsaif -scope $env(POWER_SCOPE) -hierarchy -eot -output $env(POWER_SAIF_FILE) -overwrite

stop -create -name power_end -condition [format {[value %s] == 1} $env(POWER_END_SIGNAL)] -delbreak 1
if { [info exists env(POWER_DURATION)] && $env(POWER_DURATION) ne "" } {
  run $env(POWER_DURATION) ns
} else {
  run
}
dumpsaif -end
puts "<POWER:INFO> end @ [time ns]"

# the rest is only the UART output of the testbench
exit
