(*
  Candidate memory-mailbox adapter for Easy521 REAL32 BESS control.
  Call exactly once per 5 ms scan. All data is non-retained (see variable CSV).
  Seven inputs/commands are pu; SOC is 0..1. Input sequence is positive DINT,
  monotonic for one session; no rollover or live-session takeover is supported.

  This is logical memory only, with NO confirmed D/Modbus address binding and
  no vendor Ethernet instruction. A server adapter must commit complete input
  blocks atomically or publish begin BEFORE fields and end AFTER all fields.
  The PC must keep one outstanding frame and wait for consumed sequence.
  Bookends alone do not prove a real Modbus server's write order or atomicity.

  Input flags: enable=1, reset=2, snapshot-valid=4 (0..7). Reset is a one-scan
  pulse on frame acceptance. First valid frame after startup/invalid/timeout
  clears the core once; the next scan computes from the held snapshot.
  Timeout is iTimeoutScans*5 ms, default20=100ms. Age0 is the acceptance scan;
  at age>=timeout output-valid clears and commands zero, estimator freezes.
  Range-invalid frames are consumed, rejected, and require reinitialization.
  Core-invalid output cannot establish that a downstream actuator stopped.
*)

xResetPulse := FALSE;
IF (diInputSeqBegin > 0) AND (diInputSeqBegin = diInputSeqEnd)
   AND (diInputSeqBegin > diHeldInputSeq) THEN
    (* Copy staging data only at a newly committed frame; direct input writes
       with an unchanged sequence never change the held controller snapshot. *)
    diAcceptedSeq := diInputSeqBegin;
    iHeldFlags := iInputFlags;
    rHeldVpu := rInputVpu;
    rHeldPline := rInputPline;
    rHeldQline := rInputQline;
    rHeldLoading := rInputLoading;
    rHeldSOC := rInputSOC;
    rHeldPess := rInputPess;
    rHeldQess := rInputQess;
    IF (diInputSeqBegin = diAcceptedSeq) AND (diInputSeqEnd = diAcceptedSeq) THEN
        diHeldInputSeq := diAcceptedSeq;
        iAgeScans := 0;
        xSeen := TRUE;
        xResetPulse := (iHeldFlags = 2) OR (iHeldFlags = 3)
                       OR (iHeldFlags = 6) OR (iHeldFlags = 7);
    ELSE
        (* Concurrent commit observed during copying: retain invalid status.
           This does not repair a server that writes both bookends early. *)
        xSeen := FALSE;
        xResetPending := TRUE;
    END_IF;
ELSE
    (* Guard before INT addition, avoiding signed wrap at the saturation age. *)
    IF iAgeScans < 32767 THEN
        iAgeScans := iAgeScans + 1;
    END_IF;
END_IF;

xEnabled := (iHeldFlags = 1) OR (iHeldFlags = 3)
            OR (iHeldFlags = 5) OR (iHeldFlags = 7);
xSnapshotValid := xSeen AND (iHeldFlags >= 4) AND (iHeldFlags <= 7)
    AND (iTimeoutScans >= 1) AND (iAgeScans < iTimeoutScans)
    AND (rHeldVpu >= 0.5) AND (rHeldVpu <= 1.5)
    AND (rHeldPline >= -2.5) AND (rHeldPline <= 2.5)
    AND (rHeldQline >= -2.5) AND (rHeldQline <= 2.5)
    AND (rHeldLoading >= 0.0) AND (rHeldLoading <= 2.0)
    AND (rHeldSOC >= 0.0) AND (rHeldSOC <= 1.0)
    AND (rHeldPess >= -1.0) AND (rHeldPess <= 1.0)
    AND (rHeldQess >= -1.0) AND (rHeldQess <= 1.0);

IF NOT xSnapshotValid THEN
    xResetPending := TRUE;
END_IF;
xResetCore := xResetPulse OR (xResetPending AND xSnapshotValid);
fbBESS(xEnable := xEnabled, xReset := xResetCore, xInputValid := xSnapshotValid,
       rVpu := rHeldVpu, rPline := rHeldPline, rQline := rHeldQline,
       rLoading := rHeldLoading, rSOC := rHeldSOC, rPess := rHeldPess,
       rQess := rHeldQess);
IF xSnapshotValid THEN
    xResetPending := FALSE;
END_IF;

(* Publish begin first and end last. Modbus readback accepts only equal positive
   bookends and its requested consumed-input sequence. Actual memory barriers
   and server snapshot atomicity must be validated at target integration. *)
IF diOutputPublishBegin >= 2147483646 THEN
    diOutputPublishBegin := 1;
ELSE
    diOutputPublishBegin := diOutputPublishBegin + 1;
END_IF;
(* The public consumed sequence must change inside the publication bookends.
   Updating it during input acceptance could pair a new sequence with the old
   commands while both public bookends still contained the previous value. *)
diConsumedInputSeq := diHeldInputSeq;
rOutputPcmd := fbBESS.rPcmd;
rOutputQcmd := fbBESS.rQcmd;
iOutputMode := fbBESS.iMode;
iOutputFlags := 0;
IF fbBESS.xReady THEN
    iOutputFlags := 1;
END_IF;
IF xSnapshotValid AND xEnabled AND fbBESS.xReady AND (NOT xResetCore) THEN
    iOutputFlags := iOutputFlags + 2;
END_IF;
diOutputPublishEnd := diOutputPublishBegin;
