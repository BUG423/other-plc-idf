FUNCTION_BLOCK FB_BESS_AdaptiveSupervisor_Easy521
VAR_INPUT
    xEnable : BOOL := FALSE;
    xReset : BOOL := FALSE;
    xInputValid : BOOL := FALSE;
    rVpu : REAL := 0.0;
    rPline : REAL := 0.0;
    rQline : REAL := 0.0;
    rLoading : REAL := 0.0;
    rSOC : REAL := 0.0;
    rPess : REAL := 0.0;
    rQess : REAL := 0.0;
END_VAR
VAR_OUTPUT
    rPcmd : REAL := 0.0;
    rQcmd : REAL := 0.0;
    iMode : INT := 0;
    rSensVP : REAL := 0.0;
    rSensVQ : REAL := 0.0;
    rInfluenceP : REAL := 0.0;
    rInfluenceQ : REAL := 0.0;
    rConfidence : REAL := 0.0;
    xReady : BOOL := FALSE;
END_VAR
VAR
    xLow : BOOL := FALSE;
    iRecoverCount : INT := 0;
    iDirection : INT := 0;
    iUvCount : INT := 0;
    xQLatched : BOOL := FALSE;
    rAnchorV : REAL := 0.0;
    rAnchorPline : REAL := 0.0;
    rAnchorQline : REAL := 0.0;
    rAnchorPess : REAL := 0.0;
    rAnchorQess : REAL := 0.0;
    iEstimatorCount : INT := 0;
    rSVP : REAL := 0.0;
    rSVQ : REAL := 0.0;
    rKP : REAL := 0.0;
    rKQ : REAL := 0.0;
    rCVP : REAL := 0.0;
    rCVQ : REAL := 0.0;
    rCKP : REAL := 0.0;
    rCKQ : REAL := 0.0;
    xInitialized : BOOL := FALSE;
    rDV : REAL := 0.0;
    rDPL : REAL := 0.0;
    rDQL : REAL := 0.0;
    rDP : REAL := 0.0;
    rDQ : REAL := 0.0;
    rSample : REAL := 0.0;
    rVnativeEstimate : REAL := 0.0;
    rPnative : REAL := 0.0;
    rQnative : REAL := 0.0;
    rSnative : REAL := 0.0;
    rSline : REAL := 0.0;
    rNativeLoading : REAL := 0.0;
    rSlimit : REAL := 0.0;
    rEV : REAL := 0.0;
    rRawQ : REAL := 0.0;
    rPvoltage : REAL := 0.0;
    rQafter : REAL := 0.0;
    rPtarget : REAL := 0.0;
    rPover : REAL := 0.0;
END_VAR
(*
  AutoShop LiteST body for FB_BESS_AdaptiveSupervisor_Easy521.
  Target: Inovance Easy521-0808TN.
  Create the FB and variables in AutoShop, then paste this BODY only.
  Execute the calling program in a 5 ms constant-cycle task.
*)

IF xReset THEN
    xLow := FALSE;
    iRecoverCount := 0;
    iDirection := 0;
    iUvCount := 0;
    xQLatched := FALSE;
    rAnchorV := 0.0;
    rAnchorPline := 0.0;
    rAnchorQline := 0.0;
    rAnchorPess := 0.0;
    rAnchorQess := 0.0;
    iEstimatorCount := 0;
    rSVP := 0.0;
    rSVQ := 0.0;
    rKP := 0.0;
    rKQ := 0.0;
    rCVP := 0.0;
    rCVQ := 0.0;
    rCKP := 0.0;
    rCKQ := 0.0;
    xInitialized := FALSE;

    rPcmd := 0.0;
    rQcmd := 0.0;
    iMode := 0;
    rSensVP := 0.0;
    rSensVQ := 0.0;
    rInfluenceP := 0.0;
    rInfluenceQ := 0.0;
    rConfidence := 0.0;
    xReady := FALSE;
    RETURN;
END_IF;

(* Fail-safe output and state freeze when the measurement snapshot is invalid. *)
IF (NOT xEnable) OR (NOT xInputValid) THEN
    rPcmd := 0.0;
    rQcmd := 0.0;
    iMode := 0;
    xReady := xInitialized;
    RETURN;
END_IF;

(* Online estimator initialization and 10-scan update window. *)
IF NOT xInitialized THEN
    rAnchorV := rVpu;
    rAnchorPline := rPline;
    rAnchorQline := rQline;
    rAnchorPess := rPess;
    rAnchorQess := rQess;
    iEstimatorCount := 0;
    rSVP := 0.12;
    rSVQ := 0.10;
    rKP := 1.0;
    rKQ := 1.0;
    xInitialized := TRUE;
ELSE
    iEstimatorCount := iEstimatorCount + 1;
    IF iEstimatorCount >= 10 THEN
        rDV := rVpu - rAnchorV;
        rDPL := rPline - rAnchorPline;
        rDQL := rQline - rAnchorQline;
        rDP := rPess - rAnchorPess;
        rDQ := rQess - rAnchorQess;

        IF (ABS(rDV) <= 0.03)
           AND (ABS(rDQ) >= 0.003)
           AND (ABS(rDQ) >= 1.5 * ABS(rDP)) THEN
            rSample := (rDV - rSVP * rDP) / rDQ;
            IF (rSample >= 0.01) AND (rSample <= 0.4) THEN
                rSVQ := (1.0 - 0.08) * rSVQ + 0.08 * rSample;
                rCVQ := MIN(1.0, rCVQ + 0.05);
            END_IF;
        END_IF;

        IF (ABS(rDV) <= 0.03)
           AND (ABS(rDP) >= 0.003)
           AND (ABS(rDP) >= 1.5 * ABS(rDQ)) THEN
            rSample := (rDV - rSVQ * rDQ) / rDP;
            IF (rSample >= 0.01) AND (rSample <= 0.4) THEN
                rSVP := (1.0 - 0.08) * rSVP + 0.08 * rSample;
                rCVP := MIN(1.0, rCVP + 0.05);
            END_IF;
        END_IF;

        IF (ABS(rDP) >= 0.003)
           AND (ABS(rDP) >= 1.5 * ABS(rDQ)) THEN
            rSample := -rDPL / rDP;
            IF (rSample >= 0.2) AND (rSample <= 1.5) THEN
                rKP := (1.0 - 0.08) * rKP + 0.08 * rSample;
                rCKP := MIN(1.0, rCKP + 0.05);
            END_IF;
        END_IF;

        IF (ABS(rDQ) >= 0.003)
           AND (ABS(rDQ) >= 1.5 * ABS(rDP)) THEN
            rSample := -rDQL / rDQ;
            IF (rSample >= 0.2) AND (rSample <= 1.5) THEN
                rKQ := (1.0 - 0.08) * rKQ + 0.08 * rSample;
                rCKQ := MIN(1.0, rCKQ + 0.05);
            END_IF;
        END_IF;

        rAnchorV := rVpu;
        rAnchorPline := rPline;
        rAnchorQline := rQline;
        rAnchorPess := rPess;
        rAnchorQess := rQess;
        iEstimatorCount := 0;
    END_IF;
END_IF;

rSVP := MIN(0.4, MAX(0.01, rSVP));
rSVQ := MIN(0.4, MAX(0.01, rSVQ));
rKP := MIN(1.5, MAX(0.2, rKP));
rKQ := MIN(1.5, MAX(0.2, rKQ));

(* Low-voltage state machine. *)
rVnativeEstimate := rVpu - rSVP * rPess - rSVQ * rQess;
IF NOT xLow THEN
    IF rVpu < 0.95 THEN
        xLow := TRUE;
        iRecoverCount := 0;
    END_IF;
ELSE
    IF (rVpu > 0.975) AND (rVnativeEstimate > 0.95) THEN
        iRecoverCount := MIN(10, iRecoverCount + 1);
    ELSE
        iRecoverCount := 0;
    END_IF;

    IF iRecoverCount >= 10 THEN
        xLow := FALSE;
        iRecoverCount := 0;
        iUvCount := 0;
        xQLatched := FALSE;
    END_IF;
END_IF;

(* Reconstruct feeder behavior without the BESS contribution. *)
rPnative := rPline + rKP * rPess;
rQnative := rQline + rKQ * rQess;
rSnative := SQRT(rPnative * rPnative + rQnative * rQnative);
rSline := SQRT(rPline * rPline + rQline * rQline);
rNativeLoading := 0.0;
rSlimit := 0.0;

IF (rLoading > 0.000001) AND (rSline > 0.000001) THEN
    rSlimit := 0.95 * rSline / rLoading;
    rNativeLoading := rLoading * rSnative / rSline;
END_IF;

(* Forward/reverse overload state machine with hysteresis. *)
IF (iDirection = 0) AND (rNativeLoading > 1.0) THEN
    IF rPnative > 0.0 THEN
        iDirection := 1;
    ELSIF rPnative < 0.0 THEN
        iDirection := -1;
    END_IF;
ELSIF (iDirection <> 0) AND (rNativeLoading < 0.95) THEN
    iDirection := 0;
END_IF;

rPcmd := 0.0;
rQcmd := 0.0;
iMode := 0;

(* Mode 1: low voltage, reactive support first. *)
IF xLow THEN
    rEV := 0.98 - rVpu;
    rRawQ := rQess + 0.75 * rEV / MAX(rSVQ, 0.01);
    rQcmd := MIN(0.4, MAX(0.0, rRawQ));

    IF NOT xQLatched THEN
        IF (rQcmd >= 0.95 * 0.4) AND (rQess >= 0.95 * 0.4) THEN
            iUvCount := MIN(10, iUvCount + 1);
        ELSE
            iUvCount := MAX(0, iUvCount - 1);
        END_IF;

        IF iUvCount >= 10 THEN
            xQLatched := TRUE;
        END_IF;
    END_IF;

    IF xQLatched AND (rSOC > 0.1 + 0.02) THEN
        rPvoltage := MIN(0.8, MAX(0.0, rPess + 0.65 * rEV / MAX(rSVP, 0.01)));
        rPcmd := rPvoltage;

        IF (iDirection > 0) AND (rSlimit > 0.000001) THEN
            rQafter := rQnative - rKQ * rQcmd;
            rPtarget := SQRT(MAX(rSlimit * rSlimit - rQafter * rQafter, 0.0));
            rPover := MAX(0.0, (rPnative - rPtarget) / MAX(rKP, 0.2));
            rPcmd := MAX(rPcmd, MIN(0.8, rPover));
        END_IF;
    END_IF;
    iMode := 1;

(* Modes 2/3: feeder overload without low voltage. *)
ELSIF (iDirection <> 0) AND (rSlimit > 0.000001) THEN
    rPtarget := SQRT(MAX(rSlimit * rSlimit - rQnative * rQnative, 0.0));
    IF (iDirection > 0) AND (rSOC > 0.1 + 0.02) THEN
        rPcmd := MIN(0.8, MAX(0.0, (rPnative - rPtarget) / MAX(rKP, 0.2)));
        iMode := 2;
    ELSIF (iDirection < 0) AND (rSOC < 0.9 - 0.02) THEN
        rPcmd := MAX(-0.8, MIN(0.0, (rPnative + rPtarget) / MAX(rKP, 0.2)));
        iMode := 3;
    END_IF;
ELSE
    iUvCount := 0;
    xQLatched := FALSE;
END_IF;

rSensVP := rSVP;
rSensVQ := rSVQ;
rInfluenceP := rKP;
rInfluenceQ := rKQ;
rConfidence := 0.25 * (rCVP + rCVQ + rCKP + rCKQ);
xReady := TRUE;

END_FUNCTION_BLOCK

FUNCTION_BLOCK FB_BESS_Mailbox
VAR_INPUT
    diInputSeqBegin : DINT := 0;
    iInputFlags : INT := 0;
    rInputVpu : REAL := 0.0;
    rInputPline : REAL := 0.0;
    rInputQline : REAL := 0.0;
    rInputLoading : REAL := 0.0;
    rInputSOC : REAL := 0.0;
    rInputPess : REAL := 0.0;
    rInputQess : REAL := 0.0;
    (* Explicit four-measurement profile: trusted local chart58 state estimate.
       False preserves the original seven-input snapshot exactly. These three
       values update every nominal5ms task, without pretending a new network
       measurement arrived or resetting its receive-age timeout. Non-retained;
       the caller initializes SOC=.6 and advances plant AFTER this FB call.
       They are model states, never measured BMS/actuator feedback. *)
    xUseModelFeedback : BOOL := FALSE;
    rModelSOC : REAL := 0.6;
    rModelPess : REAL := 0.0;
    rModelQess : REAL := 0.0;
    diInputSeqEnd : DINT := 0;
    iTimeoutScans : INT := 20;
END_VAR
VAR_OUTPUT
    diOutputPublishBegin : DINT := 0;
    diConsumedInputSeq : DINT := 0;
    iOutputFlags : INT := 0;
    rOutputPcmd : REAL := 0.0;
    rOutputQcmd : REAL := 0.0;
    iOutputMode : INT := 0;
    diOutputPublishEnd : DINT := 0;
    iAgeScans : INT := 32767;
END_VAR
VAR
    diAcceptedSeq : DINT := 0;
    diHeldInputSeq : DINT := 0;
    iHeldFlags : INT := 0;
    rHeldVpu : REAL := 0.0;
    rHeldPline : REAL := 0.0;
    rHeldQline : REAL := 0.0;
    rHeldLoading : REAL := 0.0;
    rHeldSOC : REAL := 0.0;
    rHeldPess : REAL := 0.0;
    rHeldQess : REAL := 0.0;
    rCoreSOC : REAL := 0.0;
    rCorePess : REAL := 0.0;
    rCoreQess : REAL := 0.0;
    xSeen : BOOL := FALSE;
    xEnabled : BOOL := FALSE;
    xSnapshotValid : BOOL := FALSE;
    xResetPulse : BOOL := FALSE;
    xResetPending : BOOL := TRUE;
    xResetCore : BOOL := FALSE;
    fbBESS : FB_BESS_AdaptiveSupervisor_Easy521;
END_VAR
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
rCoreSOC := rHeldSOC;
rCorePess := rHeldPess;
rCoreQess := rHeldQess;
IF xUseModelFeedback THEN
    rCoreSOC := rModelSOC;
    rCorePess := rModelPess;
    rCoreQess := rModelQess;
END_IF;
xSnapshotValid := xSeen AND (iHeldFlags >= 4) AND (iHeldFlags <= 7)
    AND (iTimeoutScans >= 1) AND (iAgeScans < iTimeoutScans)
    AND (rHeldVpu >= 0.5) AND (rHeldVpu <= 1.5)
    AND (rHeldPline >= -2.5) AND (rHeldPline <= 2.5)
    AND (rHeldQline >= -2.5) AND (rHeldQline <= 2.5)
    AND (rHeldLoading >= 0.0) AND (rHeldLoading <= 2.0)
    AND (rCoreSOC >= 0.0) AND (rCoreSOC <= 1.0)
    AND (rCorePess >= -1.0) AND (rCorePess <= 1.0)
    AND (rCoreQess >= -1.0) AND (rCoreQess <= 1.0);

IF NOT xSnapshotValid THEN
    xResetPending := TRUE;
END_IF;
xResetCore := xResetPulse OR (xResetPending AND xSnapshotValid);
fbBESS(xEnable := xEnabled, xReset := xResetCore, xInputValid := xSnapshotValid,
       rVpu := rHeldVpu, rPline := rHeldPline, rQline := rHeldQline,
       rLoading := rHeldLoading, rSOC := rCoreSOC, rPess := rCorePess,
       rQess := rCoreQess);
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

END_FUNCTION_BLOCK
PROGRAM MAIN
VAR
    INPUT_SEQ_BEGIN : DINT := 0;
    INPUT_FLAGS : INT := 0;
    VPU : REAL := 0.0;
    PLINE : REAL := 0.0;
    QLINE : REAL := 0.0;
    LOADING : REAL := 0.0;
    SOC : REAL := 0.0;
    PESS : REAL := 0.0;
    QESS : REAL := 0.0;
    INPUT_SEQ_END : DINT := 0;
    TIMEOUT_SCANS : INT := 20;
    OUTPUT_PUBLISH_BEGIN : DINT := 0;
    CONSUMED_SEQ : DINT := 0;
    OUTPUT_FLAGS : INT := 0;
    PCMD : REAL := 0.0;
    QCMD : REAL := 0.0;
    MODE : INT := 0;
    OUTPUT_PUBLISH_END : DINT := 0;
    AGE_SCANS : INT := 0;
    mailbox : FB_BESS_Mailbox;
END_VAR
mailbox(
    diInputSeqBegin := INPUT_SEQ_BEGIN,
    iInputFlags := INPUT_FLAGS,
    rInputVpu := VPU,
    rInputPline := PLINE,
    rInputQline := QLINE,
    rInputLoading := LOADING,
    rInputSOC := SOC,
    rInputPess := PESS,
    rInputQess := QESS,
    diInputSeqEnd := INPUT_SEQ_END,
    iTimeoutScans := TIMEOUT_SCANS
);
OUTPUT_PUBLISH_BEGIN := mailbox.diOutputPublishBegin;
CONSUMED_SEQ := mailbox.diConsumedInputSeq;
OUTPUT_FLAGS := mailbox.iOutputFlags;
PCMD := mailbox.rOutputPcmd;
QCMD := mailbox.rOutputQcmd;
MODE := mailbox.iOutputMode;
OUTPUT_PUBLISH_END := mailbox.diOutputPublishEnd;
AGE_SCANS := mailbox.iAgeScans;
END_PROGRAM
CONFIGURATION Config0
RESOURCE Res0 ON PLC
TASK scan (INTERVAL := T#5ms, PRIORITY := 0);
PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
