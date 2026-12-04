(* Generic combinational logic for offline LD export. No target I/O binding.
 * Inputs/outputs are BOOL; task cycle and physical addresses belong to the
 * application's target adapter. This file performs no communication itself.
 *)
PROGRAM BooleanLadder
VAR_INPUT
    Enable : BOOL;
    LocalStart : BOOL;
    RemoteStart : BOOL;
    Stop : BOOL;
END_VAR
VAR_OUTPUT
    Run : BOOL;
    Ready : BOOL;
END_VAR
Run := Enable AND (LocalStart OR RemoteStart) AND NOT Stop;
Ready := Enable AND NOT Stop;
END_PROGRAM
