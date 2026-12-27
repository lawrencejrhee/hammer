#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
#  hammer-vlsi plugin for Cadence Joules.
#
#  See LICENSE for licence details.

import contextlib
import json
import shutil
from typing import Any, List, Dict, Optional, Tuple

import os
import errno
import re
from textwrap import dedent
from datetime import datetime

from hammer.vlsi import HammerPowerTool, HammerToolStep, HammerToolHookAction, HammerTool, HookLocation, \
                        MMMCCornerType, FlowLevel, PowerReport, substep_resume
from hammer.logging import HammerVLSILogging

from hammer.common.cadence import CadenceTool

from . import saved_design

class Joules(HammerPowerTool, CadenceTool):

    @property
    def post_synth_sdc(self) -> Optional[str]:
        return None

    def tool_config_prefix(self) -> str:
        return "power.joules"

    @property
    def env_vars(self) -> Dict[str, str]:
        new_dict = dict(super().env_vars)
        new_dict["JOULES_BIN"] = self.get_setting("power.joules.joules_bin")
        return new_dict
    
    @property
    def generated_scripts_dir(self) -> str:
        return os.path.join(self.run_dir, "generated-scripts")

    @property
    def load_power_script(self) -> str:
        return os.path.join(self.generated_scripts_dir, "load_power")
    
    @property
    def load_power_tcl(self) -> str:
        return self.load_power_script + ".tcl"

    @property
    def _step_transitions(self) -> List[Tuple[str, str]]:
        """
        Private helper property to keep track of which steps we ran so that we
        can create symlinks.
        This is a list of (pre, post) steps
        """
        return self.attr_getter("__step_transitions", [])

    @_step_transitions.setter
    def _step_transitions(self, value: List[Tuple[str, str]]) -> None:
        self.attr_setter("__step_transitions", value)

    @property
    def _design_note(self) -> str:
        """What the design in pre_report_power was built from."""
        return os.path.join(self.run_dir, "joules-design.json")

    @property
    def _design_saved(self) -> str:
        """The file that Joules makes as soon as it has saved the design."""
        return os.path.join(self.run_dir, "joules-design.saved")

    @property
    def _steps_up_to_report(self) -> List[str]:
        """The steps up to report_power that have a database, or none when the run does not get from the start to it."""
        steps = [step for _, step in self._step_transitions]
        if "report_power" not in steps or self._step_transitions[0][0] != self.first_step.name:
            return []
        return steps[:steps.index("report_power") + 1]

    def _design_inputs(self, commands: str) -> Dict[str, str]:
        path = {**os.environ, **self.env_vars}.get("PATH")
        joules = os.path.realpath(shutil.which(self.get_setting("power.joules.joules_bin"), path=path) or "")
        return {**saved_design.inputs(commands, self.run_dir), "joules": f"{joules} {saved_design.digest(joules)}"}

    def _design_databases(self) -> List[Any]:
        return [substep_resume._ck_state(self.run_dir, step) for step in self._steps_up_to_report]

    def run_persistent_step(self, pst: HammerToolHookAction, target_step: HammerToolStep) -> bool:
        start = len(self.output)
        done = super().run_persistent_step(pst, target_step)
        if not self._steps_up_to_report:
            self.attr_setter("_lasting", self.attr_getter("_lasting", []) + [(pst, self.output[start:])])
        return done

    def _go_on_from_saved_design(self) -> None:
        """
        Leave out the commands that build the design when an earlier run has saved it and nothing that it was built from
        has changed. What stays is what a run from the step report_power does.
        """
        use, steps = self.attr_getter("_saved_design", ""), self._steps_up_to_report
        end = next((i for i, text in enumerate(self.output, 1) if text.endswith("ln -sfn pre_report_power latest")), 0)
        if not use or not steps or not end:
            return
        commands = "\n".join(self.output[:end])
        try:
            inputs = self._design_inputs(commands)
        except saved_design.NotKnown as e:
            self.logger.info(f"Joules builds the design in each run, as only Joules knows all that this brings in: {e}")
            return
        note = {}  # type: Dict[str, Any]
        if use == "reuse":
            with contextlib.suppress(OSError, ValueError), open(self._design_note) as f:
                note = json.load(f)
        if note:
            changed = sorted({name for name, _ in set(note["inputs"].items()) ^ set(inputs.items())})
            if changed:
                self.logger.info(f"Joules builds the design again, as this has changed: {', '.join(changed[:5])}")
            elif note["databases"] == self._design_databases():
                self.logger.info("The design has not changed since the last run, so Joules goes on from the saved one.")
                lasting = self.attr_getter("_lasting", [])
                settings = [cmd for pst, cmds in lasting if pst.location == HookLocation.PersistentStep for cmd in cmds]
                passed = [self.first_step.name, *steps[:-1]]
                later = [cmd for pst, cmds in lasting if pst.location == HookLocation.PersistentPostStep or (
                    pst.location == HookLocation.PersistentPreStep and pst.target_name not in passed) for cmd in cmds]
                self.output[:end] = settings + ["read_db pre_report_power"] + later
                self.attr_setter("_went_on", True)
                return
        with contextlib.suppress(FileNotFoundError):
            os.remove(self._design_saved)
        self.output.insert(end, f"close [open {{{self._design_saved}}} w]")
        self.attr_setter("_built_from", (commands, inputs))

    def _note_design(self, succeeded: bool) -> None:
        """
        Note what the design was built from that this run has saved, unless some of that was edited meanwhile. After a
        failed run that went on from a saved design, the next one builds it again.
        """
        if self.attr_getter("_went_on", False) and not succeeded:
            os.remove(self._design_note)
        commands, inputs = self.attr_getter("_built_from", ("", {}))
        databases = self._design_databases()
        if inputs and all(databases) and os.path.exists(self._design_saved):
            with contextlib.suppress(saved_design.NotKnown):
                if self._design_inputs(commands) == inputs:
                    with open(self._design_note, "w") as f:
                        json.dump({"inputs": inputs, "databases": databases}, f, indent=1)

    def do_pre_steps(self, first_step: HammerToolStep) -> bool:
        assert super().do_pre_steps(first_step)
        # Restore from the last checkpoint if we're not starting over.
        if first_step != self.first_step:
            self.block_append("read_db pre_{step}".format(step=first_step.name))
            # NOTE: reading stimulus from this sdb file just errors out, unsure why
            # if os.path.exists(self.sdb_path):
            #     self.block_append(f"read_stimulus -format sdb -file {self.sdb_path}")
        return True

    def do_between_steps(self, prev: HammerToolStep, next: HammerToolStep) -> bool:
        assert super().do_between_steps(prev, next)
        # Write a checkpoint to disk.
        self.block_append("write_db -all_root_attributes -to_file pre_{step}".format(step=next.name))
        # Symlink the database to latest for load_power script later.
        self.block_append("ln -sfn pre_{step} latest".format(step=next.name))
        self._step_transitions = self._step_transitions + [(prev.name, next.name)]
        return True

    def do_post_steps(self) -> bool:
        assert super().do_post_steps()
        # Create symlinks for post_<step> to pre_<step+1> to improve usability.
        try:
            for prev, next in self._step_transitions:
                os.symlink(
                    os.path.join(self.run_dir, "pre_{next}".format(next=next)), # src
                    os.path.join(self.run_dir, "post_{prev}".format(prev=prev)) # dst
                )
        except OSError as e:
            if e.errno != errno.EEXIST:
                self.logger.warning("Failed to create post_* symlinks: " + str(e))

        # Create db post_<last step>
        # TODO: this doesn't work if you're only running the very last step
        if len(self._step_transitions) > 0:
            last = "post_{step}".format(step=self._step_transitions[-1][1])
            self.block_append("write_db -to_file {last}".format(last=last))
            # Symlink the database to latest for load_power script later.
            self.block_append("ln -sfn {last} latest".format(last=last))

        return self.run_joules()
    
    def get_tool_hooks(self) -> List[HammerToolHookAction]:
        return [self.make_persistent_hook(joules_global_settings)]

    @property
    def steps(self) -> List[HammerToolStep]:
        return self.make_steps_from_methods([
            self.init_design,
            self.synthesize_design,
            self.report_power,
        ])

    def check_level(self) -> bool:
        if self.level == FlowLevel.RTL or self.level == FlowLevel.SYN:
            return True
        else:
            self.logger.error("The FlowLevel is invalid. The Joules plugin only supports RTL and post-synthesis analysis. Check your power tool setting and flow step.")
            return False

    def init_technology(self) -> bool:
        # libs, define RAMs, define corners
        block_append = self.block_append

        corners = self.get_mmmc_corners()
        if MMMCCornerType.Extra in list(map(lambda corner: corner.type, corners)):
            for corner in corners:
                if corner.type is MMMCCornerType.Extra:
                    block_append("read_libs {EXTRA_LIBS} -domain extra -infer_memory_cells".format(EXTRA_LIBS=self.get_timing_libs(corner)))
                    break
        elif MMMCCornerType.Setup in list(map(lambda corner: corner.type, corners)):
            for corner in corners:
                if corner.type is MMMCCornerType.Setup:
                    block_append("read_libs {SETUP_LIBS} -domain setup -infer_memory_cells".format(SETUP_LIBS=self.get_timing_libs(corner)))
                    break
        elif MMMCCornerType.Hold in list(map(lambda corner: corner.type, corners)):
            for corner in corners:
                if corner.type is MMMCCornerType.Hold:
                    block_append("read_libs {HOLD_LIBS} -domain hold -infer_memory_cells".format(HOLD_LIBS=self.get_timing_libs(corner)))
                    break
        else:
            self.logger.error("No corners found")
            return False
        return True

    def init_design(self) -> bool:
        if not self.check_level(): return False
        if not self.init_technology(): return False
        block_append = self.block_append

        top_module = self.get_setting("power.inputs.top_module")
        # Replace . to / formatting in case argument passed from sim tool
        tb_dut = self.tb_dut.replace(".", "/")

        defines = self.get_setting("power.inputs.defines",[])
        defines_str = " ".join(["-define "+d for d in defines])

        if self.level == FlowLevel.RTL:
            # We are switching working directories and Joules still needs to find paths.
            abspath_input_files = list(map(lambda name: os.path.join(os.getcwd(), name), self.input_files))  # type: List[str]
            # Read in the design files
            block_append("""read_hdl {DEFINES} -sv {FILES}""".format(
                DEFINES=defines_str,
                FILES=" ".join(abspath_input_files)))

        # Setup the power specification
        power_spec_arg = self.map_power_spec_name()
        power_spec_file = self.create_power_spec()
        if not power_spec_arg or not power_spec_file:
            return False

        block_append("read_power_intent -{tpe} {spec} -module {TOP_MODULE}".format(tpe=power_spec_arg, spec=power_spec_file, TOP_MODULE=top_module))

        # Set options pre-elaboration
        block_append("set_db leakage_power_effort medium")
        block_append("set_db lp_insert_clock_gating true")

        if self.level == FlowLevel.RTL:
            # Elaborate the design
            block_append("elaborate {TOP_MODULE}".format(TOP_MODULE=top_module))
        elif self.level == FlowLevel.SYN:
            # Read in the synthesized netlist
            block_append("read_netlist {DEFINES} {FILES}".format(
                DEFINES=defines_str,
                FILES=" ".join(self.input_files)))

            # Read in the post-synth SDCs
            block_append("read_sdc {}".format(self.sdc))
        
        block_append("apply_power_intent")
        block_append("commit_power_intent")
        
        return True


    def synthesize_design(self) -> bool:
        block_append = self.block_append

        if self.level == FlowLevel.RTL:
            # Generate and read the SDCs
            sdc_files = self.generate_sdc_files()  # type: List[str]
            block_append("read_sdc {}".format(" ".join(sdc_files)))
            block_append("syn_power -effort medium")

        return True


    @property
    def stim_aliases(self) -> List[str]:
        """
        Private helper property to keep track of which stimuli aliases have already been read
        """
        return self.attr_getter("__stim_aliases", [])
    @stim_aliases.setter
    def stim_aliases(self, value: List[str]) -> None:
        self.attr_setter("__stim_aliases", value)

    def get_alias_name(self, read_stim_cmd, name: Optional[str] = None) -> Tuple[str, bool]:
        """
        Return Tuple(
            stim alias, 
            whether we already ran read_stim for this waveform
                - this is determined by alias name, which contains all possible 
                  arguments to read_stim that are currently supported by this plugin
        )

            stim alias parsing notes:
                - replace . with _ to disambiguate stimulus name with any file extension
                - replace - with _ to avoid errors with reading the cached stimulus (write_sdb -> read_stim)
                    (Joules throws an error when trying to read an SDB file where the stimulus ID contained dashes)
        """
        cmds = read_stim_cmd.split()
        idx_waveform = cmds.index('-file')+1
        waveform_path = cmds[idx_waveform]
        waveform = name or os.path.basename(waveform_path)
        alias = waveform + "_".join(cmds[idx_waveform+1:])
        for c in "./-": # symbols that will likely cause an error
            alias = alias.replace(c,'_')
        new_stim = not (alias in self.stim_aliases)
        self.stim_aliases = self.stim_aliases + [alias]
        return alias, new_stim
    

    def report_power(self) -> bool:
        block_append = self.block_append
        top_module = self.get_setting("power.inputs.top_module")
        # Replace . to / formatting in case argument passed from sim tool
        tb_dut = self.tb_dut.replace(".", "/")

        # Fixes issues seen with several different reporting commands
        self.block_append("read_db pre_report_power")

        power_report_configs = []
        # create power report config for each waveform
        for waveform in self.waveforms:
            waveform_name = '.'.join(os.path.basename(waveform).split('.')[0:-1])
            power_report_configs.append(
                PowerReport(
                    waveform_path=waveform,
                    inst=None, module=None,
                    levels=None,
                    start_time=None, end_time=None,
                    interval_list=None,
                    interval_size=None,
                    toggle_signal=None, num_toggles=None,
                    frame_count=None,
                    power_type=None,
                    report_stem=None,
                    output_formats=['report']))
        power_report_configs += self.get_power_report_configs() # append report configs from yaml file
        names = self.report_names([report.waveform_path for report in power_report_configs], 1)
        unnamed = [report.waveform_path for report in power_report_configs if report.report_stem is None]
        stems = self.report_names(unnamed, 1)
        for report in power_report_configs:
            abspath_waveform = os.path.join(os.getcwd(), report.waveform_path)
            read_stim_cmd = f"read_stimulus -file {abspath_waveform} -dut_instance {self.tb_name}/{tb_dut}"

            if report.start_time:
                read_stim_cmd += " -start {STIME}ns".format(STIME=report.start_time.value_in_units("ns"))
            if report.end_time:
                read_stim_cmd += " -end {ETIME}ns".format(ETIME=report.end_time.value_in_units("ns"))

            time_based_analysis = (report.interval_size or (report.toggle_signal and report.num_toggles))
            if report.interval_size:
                read_stim_cmd += " -interval_size {INTERVAL}ns".format(INTERVAL=report.interval_size.value_in_units("ns"))
                if report.toggle_signal:
                    self.logger.warning("Both interval_size and toggle_signal/num_toggles specified...only using interval_size for frame-based analysis.")
            elif report.toggle_signal:
                if report.num_toggles:
                    read_stim_cmd += " -cycles {NUM} {SIGNAL}".format(NUM=report.num_toggles, SIGNAL=report.toggle_signal)
                else:
                    self.logger.error("Must specify the number of toggles if the toggle signal is specified.")
                    return False

            if report.frame_count:
                read_stim_cmd += " -frame_count {FRAME_COUNT}".format(FRAME_COUNT=report.frame_count)

            stim_alias, new_stim = self.get_alias_name(read_stim_cmd, names[report.waveform_path])

            if new_stim:
                block_append(f"{read_stim_cmd} -alias {stim_alias} -append")
                # block_append(f"write_sdb -out {alias}.sdb") # NOTE: subsequent read_sdb command errors when reading this file back in, so don't cache for now
                mode = "time_based" if time_based_analysis else "average"
                block_append(f"compute_power -mode {mode} -stim {stim_alias} -append")

            # remove only file extension (last .*) in filename
            waveform_name = '.'.join(stems.get(report.waveform_path, "").split('.')[0:-1])

            inst_str = f"-inst {report.inst}" if report.inst else ""
            module_str = f"-module {report.module}" if report.module else ""
            levels_str = f"-levels {report.levels}" if report.levels else ""
            type_str = f"-types {report.power_type}" if report.power_type else "-types total"
            output_formats = set(report.output_formats) if report.output_formats else {'report'}  

            report_stem = waveform_name if report.report_stem is None else report.report_stem
            print(report_stem)
            if not report_stem.startswith('/'):
                save_dir = os.path.join(self.run_dir, 'reports')
                os.makedirs(save_dir, exist_ok=True)
                report_stem = os.path.join(save_dir, report_stem)              

            # frames TCL variable to be used across different commands
            self.append(f"set frames [get_sdb_frames -stims {stim_alias}]")
            # NOTE: including the '-frames $frames ' argument results in this Joules error: "Error: Cannot specify frame#0 if other frames are specified with -frames.""

            # use set intersection to determine whether two lists have at least one element in common
            if {'report','all'} & output_formats:
                # -frames $frames explodes the runtime & doesn't seem to change result
                h_levels_str = "-levels all" if levels_str == "" else levels_str
                self.block_append(f"report_power -stims {stim_alias} {inst_str} {module_str} {levels_str} -unit mW -out {report_stem}.power.rpt")
                self.block_append(f"report_power -stims {stim_alias} {inst_str} {module_str} {levels_str} -by_hierarchy {h_levels_str} -unit mW -out {report_stem}.hier.power.rpt")
            if {'activity','all'} & output_formats:
                self.block_append(f"report_activity -stims {stim_alias} {inst_str} {module_str} {levels_str} -out {report_stem}.activity.rpt")
                self.block_append(f"report_activity -stims {stim_alias} -by_hierarchy {levels_str} -out {report_stem}.hier.activity.rpt")
            if {'ppa','all'} & output_formats:
                root_str = inst_str.replace('-inst','-root')
                self.block_append(f"report_ppa {root_str} {module_str} > {report_stem}.ppa.rpt")
            if {'area','all'} & output_formats:
                self.block_append(f"report_area > {report_stem}.area.rpt")
            if {'plot_profile','profile','all'} & output_formats:
                if not time_based_analysis:
                    self.logger.error("Must specify either interval_size or toggle_signal+num_toggles in power.inputs.report_configs to generate plot_profile report (frame-based analysis).")
                    return False
                # NOTE: we don't include levels_str here bc category is total power anyways
                self.block_append(f"plot_power_profile -stims {stim_alias} {inst_str} {module_str} {levels_str} -by_category {{total}} {type_str} -unit mW -format png -out {report_stem}.profile.png")
            if {'write_profile','profile','all'} & output_formats:
                if not time_based_analysis:
                    self.logger.error("Must specify either interval_size or toggle_signal+num_toggles in power.inputs.report_configs to generate write_profile report (frame-based analysis).")
                    return False
                block_append(f"write_power_profile -stims {stim_alias} -root [get_insts -rtl_type hier] {levels_str} -unit mW -format fsdb -out {report_stem}.profile.fsdb")

        saifs = self.get_setting("power.inputs.saifs")
        # The files of several benchmarks have the same name, each in a folder of its own.
        for saif, saif_name in self.report_names([os.path.join(os.getcwd(), path) for path in saifs], 2).items():
            stim_alias = re.sub(r"\W", "_", saif_name)
            block_append(f"read_stimulus -file {saif} -dut_instance {self.tb_name}/{tb_dut} "
                         f"-alias {stim_alias} -append")
            block_append(f"compute_power -mode average -stim {stim_alias} -append")
            block_append(f"report_power -stims {stim_alias} -indent_inst -unit mW -out {saif_name}.report")

        return True

    def run_joules(self) -> bool:
        """Close out the power script and run Joules"""
        self._go_on_from_saved_design()
        # Quit Joules
        self.append_script_end()

        # Create power analysis script
        #   with unique filename so that multiple runs don't overwrite each others' TCL scripts
        now = datetime.now().strftime("%Y%m%d-%H%M%S")
        joules_tcl_filename = os.path.join(self.run_dir, f"joules-{now}.tcl")
        self.write_contents_to_path("\n".join(self.output), joules_tcl_filename)

        # Make sure that generated-scripts exists.
        os.makedirs(self.generated_scripts_dir, exist_ok=True)

        # Create load_power script pointing to latest (symlinked to post_<last ran step>).
        self.output.clear()
        assert self.do_pre_steps(self.first_step)
        self.append("read_db latest")
        self.write_contents_to_path("\n".join(self.output), self.load_power_tcl)

        with open(self.load_power_script, "w") as f:
            f.write(dedent(f"""
        #!/bin/bash
        cd {self.run_dir}
        source enter
        $JOULES_BIN -common_ui -files {self.load_power_tcl}
        """))
        os.chmod(self.load_power_script, 0o755)

        self.create_enter_script()

        # Build args
        args = [
            self.get_setting("power.joules.joules_bin"),
            "-files", joules_tcl_filename,
            "-common_ui",
            "-batch"
        ]

        HammerVLSILogging.enable_colour = False
        HammerVLSILogging.enable_tag = False

        output = self.run_executable(args, cwd=self.run_dir)

        HammerVLSILogging.enable_colour = True
        HammerVLSILogging.enable_tag = True

        succeeded = self.check_script_end(output, joules_tcl_filename)
        self._note_design(succeeded)
        return succeeded

def joules_global_settings(ht: HammerTool) -> bool:
    """Settings that need to be reapplied at every tool invocation"""
    assert isinstance(ht, HammerPowerTool)
    assert isinstance(ht, CadenceTool)

    max_threads = ht.get_setting("vlsi.core.max_threads")
    ht.block_append(f"set_multi_cpu_usage -local_cpu {max_threads}")
    # use super-threading to parallelize synthesis (up to 8 CPUs)
    ht.block_append("set_db auto_super_thread 1")
    # self.block_append(f"set_db super_thread_servers localhost")
    ht.block_append(f"set_db max_cpus_per_server {max_threads}")
    ht.block_append("set_db max_frame_count 100000000") # default is 1000, too low for most use-cases
    ht.create_enter_script()

    return True


tool = Joules
