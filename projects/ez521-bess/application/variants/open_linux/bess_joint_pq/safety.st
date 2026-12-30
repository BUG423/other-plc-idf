(* Independent SOC reserve supervisor, PURE CANDIDATE calculation only.
   Target syntax: MatIEC IEC61131-3 ST/REAL32; no device ABI, IO or burn path.
   Call once for a fresh trusted safety snapshot. The caller must bind source
   quality and command generation, and must latch every in-flight/unknown/
   partial write into xWriteUnresolved until that specific attempt is resolved.
   This function NEVER writes/updates acknowledgements or clears uncertainty.

   Inputs: SOC fraction0..1; last per-channel ACK P/Q in original pu capability
   P[-.8,.8],Q[0,.4]; optional solver candidate (meaningful only if valid).
   Capability and SOC guards are explicit, default original limits/.12/.88.
   xEstimatedFeedback labels model-derived SOC; it does not certify real BMS.
   All variables are NON-RETAINED, initial request/quality FALSE, outputs invalid.
   No timer/internal state. The .2s algorithm sample interval is owned by the
   calling application; this layer neither synthesizes dt nor commands a ramp.

   Priority: unresolved write OR untrusted safety fields -> no candidate;
   forbidden SOC direction in last ACK or a legal candidate -> explicit P0;
   otherwise legal optimizer output passes through; failure alone never invents0.
   Protective Q is legal optimizer Q, else the last ACK Q, checked once against
   current capability and actual apparent-power circle. No Q clipping/fabrication.
   Protection overrides ONLY normal QP rate/trust limits and marks that fact.
   It does not prove P0 was transmitted, acknowledged, applied, or that physical
   output/SOC stopped. Actuator inertia, latency and BMS independent protection
   remain external acceptance items; no automatic replay is implemented.

   Status0=PASS_THROUGH,2=NO_VALID_COMMAND,3=SOC_PROTECTIVE_P_ZERO.
   xValid must be checked together with this invocation's generation; numeric
   placeholders in invalid results are not instructions and no stale FB memory
   may be treated as a fresh result when the FB was not executed.
*)
FUNCTION_BLOCK FB_BESS_JOINT_SAFETY
VAR_INPUT
    xMeasurementValid : BOOL := FALSE;
    xEstimatedFeedback : BOOL := TRUE;
    xWriteUnresolved : BOOL := FALSE;
    rSOC : REAL := 0.6;
    rLastAckP : REAL := 0.0;
    rLastAckQ : REAL := 0.0;
    xSolverValid : BOOL := FALSE;
    rCandidateP : REAL := 0.0;
    rCandidateQ : REAL := 0.0;
    rPMin : REAL := -0.8;
    rPMax : REAL := 0.8;
    rQMin : REAL := 0.0;
    rQMax : REAL := 0.4;
    rSRated : REAL := 1.0;
    rSOCDischargeMin : REAL := 0.12;
    rSOCChargeMax : REAL := 0.88;
END_VAR
VAR_OUTPUT
    xValid : BOOL := FALSE;
    iStatus : INT := 2;
    rPcmd : REAL := 0.0;
    rQcmd : REAL := 0.0;
    xRateTrustOverride : BOOL := FALSE;
    xRequiresAck : BOOL := FALSE;
    xFeedbackEstimated : BOOL := TRUE;
END_VAR
VAR
    candidateValid : BOOL;
    protect : BOOL;
    circleValid : BOOL;
    selectedQ : REAL;
    normalizedP : REAL;
    normalizedQ : REAL;
END_VAR

xValid:=FALSE; iStatus:=2; rPcmd:=0.0; rQcmd:=0.0;
xRateTrustOverride:=FALSE; xRequiresAck:=FALSE; xFeedbackEstimated:=xEstimatedFeedback;
(* A protective write cannot settle or repeat an already unresolved write. *)
IF xWriteUnresolved OR (NOT xMeasurementValid) THEN RETURN; END_IF;
IF NOT ((ABS(rSOC)<=3.0E+30) AND
    (ABS(rLastAckP)<=3.0E+30) AND (ABS(rLastAckQ)<=3.0E+30) AND
    (ABS(rPMin)<=3.0E+30) AND (ABS(rPMax)<=3.0E+30) AND
    (ABS(rQMin)<=3.0E+30) AND (ABS(rQMax)<=3.0E+30) AND
    (ABS(rSRated)<=3.0E+30) AND
    (ABS(rSOCDischargeMin)<=3.0E+30) AND (ABS(rSOCChargeMax)<=3.0E+30))
THEN RETURN; END_IF;
IF (rSOC<0.0) OR (rSOC>1.0) OR (rLastAckP< -0.8) OR (rLastAckP>0.8)
    OR (rLastAckQ<0.0) OR (rLastAckQ>0.4)
    OR (rPMin< -0.8) OR (rPMin>0.0) OR (rPMax<=0.0) OR (rPMax>0.8)
    OR (rQMin<0.0) OR (rQMin>=rQMax) OR (rQMax>0.4) OR (rSRated<=0.0)
    OR (rSOCDischargeMin<0.0) OR (rSOCChargeMax>1.0)
    OR (rSOCDischargeMin>=rSOCChargeMax)
THEN RETURN; END_IF;

candidateValid:=xSolverValid AND (ABS(rCandidateP)<=3.0E+30)
    AND (ABS(rCandidateQ)<=3.0E+30);
IF candidateValid THEN
    candidateValid:=(rCandidateP>=rPMin) AND (rCandidateP<=rPMax)
        AND (rCandidateQ>=rQMin) AND (rCandidateQ<=rQMax);
    circleValid:=FALSE;
    IF candidateValid AND (ABS(rCandidateP)<=rSRated) AND (ABS(rCandidateQ)<=rSRated) THEN
        (* Normalize only after component checks: no tiny-S division overflow,
           nor loss of the circle through squaring a tiny positive rating. *)
        normalizedP:=rCandidateP/rSRated; normalizedQ:=rCandidateQ/rSRated;
        circleValid:=normalizedP*normalizedP+normalizedQ*normalizedQ<=1.0;
    END_IF;
    candidateValid:=candidateValid AND circleValid;
END_IF;

protect:=((rSOC<=rSOCDischargeMin) AND
    ((rLastAckP>0.0) OR (candidateValid AND (rCandidateP>0.0))))
    OR ((rSOC>=rSOCChargeMax) AND
    ((rLastAckP<0.0) OR (candidateValid AND (rCandidateP<0.0))));
IF protect THEN
    IF candidateValid THEN selectedQ:=rCandidateQ; ELSE selectedQ:=rLastAckQ; END_IF;
    (* P0 must itself be feasible under current declared capability. For P0,
       the actual S circle reduces exactly to |Q|<=Srated. *)
    IF (selectedQ<rQMin) OR (selectedQ>rQMax) OR (ABS(selectedQ)>rSRated)
    THEN RETURN; END_IF;
    rPcmd:=0.0; rQcmd:=selectedQ; xRateTrustOverride:=TRUE;
    xValid:=TRUE; xRequiresAck:=TRUE; iStatus:=3;
ELSIF candidateValid THEN
    rPcmd:=rCandidateP; rQcmd:=rCandidateQ;
    xValid:=TRUE; xRequiresAck:=TRUE; iStatus:=0;
END_IF;
END_FUNCTION_BLOCK
