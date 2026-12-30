(* Joint voltage/loading controller CANDIDATE, pure numerical calculation.
   Target syntax: IEC61131-3 ST / MatIEC, REAL32 on Easy521-like profile.
   No D mapping, Modbus operation, CPU command, deployment or verified device
   execution is implemented here. This example MAIN starts disabled.

   Call FB_BESS_JOINT_PQ only for a fresh coherent measurement. xExecute is a
   level request; outputs xValid FALSE when it is FALSE, never a stale ready
   result. rDtS is explicit elapsed time, seconds (caller must bind a physical
   clock before claiming physical slew limits). Suggested experiment sample
   period is .2s; that is not an established task execution deadline.
   rPrevP/rPrevQ are MOST RECENT CONFIRMED setpoints, not the previous computed
   candidate. rPess/rQess are measured or explicitly labelled model feedback.
   The caller owns write uncertainty/partial ACK locks and must not execute
   this solver to clear them or send an implicit zero. All fields are NON-
   RETAINED, default commands0, requestFALSE. There is no retained controller
   state, adaptive estimator, integral term or implicit SOC reset.

   Joint objective: squared voltage-band and overload hinges, effort, and
   movement from confirmed P/Q. Six convex quadratic pieces are mathematical
   active regions, NOT sequential voltage-vs-loading policy modes. Each piece
   exhaustively checks its free optimum, H-metric boundary projections and
   pairwise boundary intersections. At most15 inequalities /121 candidates
   per region, six regions. Physical/SOC/ramp/trust bounds remain hard.
   Srated uses a conservative INSCRIBED regular octagon, normals k*pi/4,
   RHS=Srated*cos(pi/8); it never enlarges the apparent-power circle.

   Status:0=OK,1=NOT_EXECUTED,2=INVALID_INPUT,3=INFEASIBLE,4=SOLVER_FAILURE.
   Failure returns xValidFALSE; numerical0 outputs are placeholders and must
   never be interpreted as an instruction. Soft residuals need not be zero
   if capabilities cannot restore the grid. No field stability guarantee.
*)
FUNCTION_BLOCK FB_BESS_JOINT_PQ
VAR_INPUT
    xExecute : BOOL := FALSE;
    xInputValid : BOOL := FALSE;
    xEstimatedFeedback : BOOL := TRUE;
    rVpu : REAL := 1.0;
    rPline : REAL := 0.0;
    rQline : REAL := 0.0;
    rLoading : REAL := 0.0;
    rSOC : REAL := 0.6;
    rPess : REAL := 0.0;
    rQess : REAL := 0.0;
    rPrevP : REAL := 0.0;
    rPrevQ : REAL := 0.0;
    rDtS : REAL := 0.2;
    rVMin : REAL := 0.95;
    rVMax : REAL := 1.05;
    rLoadingTarget : REAL := 0.95;
    rVoltageScale : REAL := 0.02;
    rLoadingScale : REAL := 0.1;
    rPMin : REAL := -0.8;
    rPMax : REAL := 0.8;
    rQMin : REAL := 0.0;
    rQMax : REAL := 0.4;
    rSRated : REAL := 1.0;
    rSOCDischargeMin : REAL := 0.12;
    rSOCChargeMax : REAL := 0.88;
    rPRate : REAL := 0.8;
    rQRate : REAL := 0.4;
    rPTrust : REAL := 0.25;
    rQTrust : REAL := 0.15;
    rWVoltage : REAL := 1.0;
    rWLoading : REAL := 1.0;
    rWEffort : REAL := 0.005;
    rWSlew : REAL := 0.02;
    rSVP : REAL := 0.12;
    rSVQ : REAL := 0.1;
    rKP : REAL := 1.0;
    rKQ : REAL := 1.0;
    rTolerance : REAL := 0.000002;
    rPowerEpsilon : REAL := 0.00000001;
END_VAR
VAR_OUTPUT
    xValid : BOOL := FALSE;
    xFeedbackEstimated : BOOL := TRUE;
    iStatus : INT := 1;
    rPcmd : REAL := 0.0;
    rQcmd : REAL := 0.0;
    rVpred : REAL := 0.0;
    rLpred : REAL := 0.0;
    rVoltageViolation : REAL := 0.0;
    rLoadingViolation : REAL := 0.0;
    rObjective : REAL := 0.0;
    diCandidateCount : DINT := 0;
END_VAR
VAR
    a : ARRAY[0..14] OF REAL;
    b : ARRAY[0..14] OF REAL;
    c : ARRAY[0..14] OF REAL;
    cp : ARRAY[0..120] OF REAL;
    cq : ARRAY[0..120] OF REAL;
    n : INT; nc : INT; i : INT; j : INT; k : INT;
    iv : INT; il : INT;
    plo : REAL; phi : REAL; qlo : REAL; qhi : REAL;
    denom : REAL; gp : REAL; gq : REAL; baseV : REAL; baseL : REAL;
    hp : REAL; hq : REAL; h12 : REAL; fp : REAL; fq : REAL;
    detH : REAL; inv11 : REAL; inv12 : REAL; inv22 : REAL;
    xp : REAL; xq : REAL; vp : REAL; vq : REAL;
    alpha : REAL; cv : REAL; cl : REAL; wv : REAL; wl : REAL;
    pscale2 : REAL; qscale2 : REAL; rhs : REAL;
    px : REAL; qx : REAL; vhat : REAL; lhat : REAL;
    vlo : REAL; vhi : REAL; lover : REAL; cost : REAL;
    haveBest : BOOL; feasible : BOOL;
END_VAR

xValid:=FALSE; iStatus:=1; xFeedbackEstimated:=xEstimatedFeedback;
rPcmd:=0.0; rQcmd:=0.0; rVpred:=0.0; rLpred:=0.0;
rVoltageViolation:=0.0; rLoadingViolation:=0.0; rObjective:=0.0;
diCandidateCount:=0;
IF NOT xExecute THEN RETURN; END_IF;
iStatus:=2;
IF NOT xInputValid THEN RETURN; END_IF;
IF NOT (ABS(rVpu) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rPline) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rQline) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rLoading) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rSOC) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rPess) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rQess) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rPrevP) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rPrevQ) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rDtS) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rVMin) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rVMax) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rLoadingTarget) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rVoltageScale) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rLoadingScale) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rPMin) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rPMax) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rQMin) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rQMax) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rSRated) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rSOCDischargeMin) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rSOCChargeMax) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rPRate) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rQRate) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rPTrust) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rQTrust) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rWVoltage) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rWLoading) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rWEffort) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rWSlew) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rSVP) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rSVQ) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rKP) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rKQ) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rTolerance) <= 3.0E+30) THEN RETURN; END_IF;
IF NOT (ABS(rPowerEpsilon) <= 3.0E+30) THEN RETURN; END_IF;
IF (rVMin<0.5) OR (rVMin>=rVMax) OR (rVMax>1.5)
    OR (rVoltageScale<=0.0) OR (rLoadingScale<=0.0)
    OR (rLoadingTarget<=0.0) OR (rLoadingTarget>2.0)
    OR (rPMin< -0.8) OR (rPMin>0.0) OR (rPMax<=0.0) OR (rPMax>0.8)
    OR (rQMin<0.0) OR (rQMin>=rQMax) OR (rQMax>0.4)
    OR (rSRated<=0.0) OR (rSOCDischargeMin<0.0) OR (rSOCChargeMax>1.0)
    OR (rSOCDischargeMin>=rSOCChargeMax)
    OR (rPRate<0.0) OR (rQRate<0.0) OR (rPTrust<0.0) OR (rQTrust<0.0)
    OR (rWVoltage<0.0) OR (rWLoading<0.0) OR (rWEffort<=0.0) OR (rWSlew<=0.0)
    OR (rSVP<0.0) OR (rSVP>1.0) OR (rSVQ<0.0) OR (rSVQ>1.0)
    OR (rKP<0.0) OR (rKP>2.0) OR (rKQ<0.0) OR (rKQ>2.0)
    OR (rTolerance<=0.0) OR (rTolerance>0.001)
    OR (rPowerEpsilon<=0.0) OR (rPowerEpsilon>0.01)
    OR (rVpu<0.5) OR (rVpu>1.5) OR (ABS(rPline)>2.5) OR (ABS(rQline)>2.5)
    OR (rLoading<0.0) OR (rLoading>2.0) OR (rSOC<0.0) OR (rSOC>1.0)
    OR (ABS(rPess)>1.0) OR (ABS(rQess)>1.0)
    OR (rPrevP< -0.8) OR (rPrevP>0.8) OR (rPrevQ<0.0) OR (rPrevQ>0.4)
    OR (rDtS<=0.0) OR (rDtS>10.0)
THEN RETURN; END_IF;

denom:=rPline*rPline+rQline*rQline;
gp:=0.0; gq:=0.0;
IF denom<=rPowerEpsilon THEN
    IF rLoading>0.000001 THEN RETURN; END_IF;
ELSE
    gp:=-rLoading*rKP*rPline/denom;
    gq:=-rLoading*rKQ*rQline/denom;
END_IF;

plo:=MAX(rPMin,MAX(rPrevP-rPRate*rDtS,rPess-rPTrust));
phi:=MIN(rPMax,MIN(rPrevP+rPRate*rDtS,rPess+rPTrust));
qlo:=MAX(rQMin,MAX(rPrevQ-rQRate*rDtS,rQess-rQTrust));
qhi:=MIN(rQMax,MIN(rPrevQ+rQRate*rDtS,rQess+rQTrust));
IF rSOC<=rSOCDischargeMin THEN phi:=MIN(phi,0.0); END_IF;
IF rSOC>=rSOCChargeMax THEN plo:=MAX(plo,0.0); END_IF;
IF (plo>phi) OR (qlo>qhi) THEN iStatus:=3; RETURN; END_IF;
(* The inner octagon is symmetric/coordinate-monotone in |P|,|Q|. If the
   point in the hard box closest to the origin is outside it, the entire hard
   domain is empty; region enumeration must never mislabel this numeric fail. *)
px:=MIN(phi,MAX(plo,0.0)); qx:=MIN(qhi,MAX(qlo,0.0));
rhs:=rSRated*0.9238795325112867;
IF (ABS(px)>rhs+rTolerance) OR (ABS(qx)>rhs+rTolerance)
    OR (0.7071067811865476*(ABS(px)+ABS(qx))>rhs+rTolerance)
THEN iStatus:=3; RETURN; END_IF;

baseV:=rVpu-rSVP*rPess-rSVQ*rQess;
baseL:=rLoading-gp*rPess-gq*rQess;
IF NOT ((rVoltageScale*rVoltageScale>0.0) AND
            (rLoadingScale*rLoadingScale>0.0) AND
            (rPMax*rPMax>0.0) AND (rQMax*rQMax>0.0))
THEN iStatus:=4; RETURN; END_IF;
wv:=rWVoltage/(rVoltageScale*rVoltageScale);
wl:=rWLoading/(rLoadingScale*rLoadingScale);
pscale2:=rPMax*rPMax; qscale2:=rQMax*rQMax;
IF NOT ((ABS(gp)<=3.0E+30) AND (ABS(gq)<=3.0E+30) AND
    (ABS(baseV)<=3.0E+30) AND (ABS(baseL)<=3.0E+30) AND
    (ABS(wv)<=3.0E+30) AND (ABS(wl)<=3.0E+30))
THEN iStatus:=4; RETURN; END_IF;
haveBest:=FALSE;

FOR iv:=0 TO 2 DO
 FOR il:=0 TO 1 DO
    hp:=(rWEffort+rWSlew)/pscale2;
    hq:=(rWEffort+rWSlew)/qscale2;
    h12:=0.0;
    fp:=-rWSlew*rPrevP/pscale2;
    fq:=-rWSlew*rPrevQ/qscale2;
    IF iv<>1 THEN
        IF iv=0 THEN cv:=baseV-rVMin; ELSE cv:=baseV-rVMax; END_IF;
        hp:=hp+wv*rSVP*rSVP; h12:=h12+wv*rSVP*rSVQ;
        hq:=hq+wv*rSVQ*rSVQ;
        fp:=fp+wv*cv*rSVP; fq:=fq+wv*cv*rSVQ;
    END_IF;
    IF il=1 THEN
        cl:=baseL-rLoadingTarget;
        hp:=hp+wl*gp*gp; h12:=h12+wl*gp*gq; hq:=hq+wl*gq*gq;
        fp:=fp+wl*cl*gp; fq:=fq+wl*cl*gq;
    END_IF;
    detH:=hp*hq-h12*h12;
    IF NOT ((detH>0.0) AND (ABS(detH)<=3.0E+30) AND (ABS(hp)<=3.0E+30) AND (ABS(hq)<=3.0E+30) AND (ABS(h12)<=3.0E+30) AND (ABS(fp)<=3.0E+30) AND (ABS(fq)<=3.0E+30)) THEN iStatus:=4; RETURN; END_IF;
    inv11:=hq/detH; inv12:=-h12/detH; inv22:=hp/detH;
    xp:=-(inv11*fp+inv12*fq); xq:=-(inv12*fp+inv22*fq);
    IF NOT ((ABS(inv11)<=3.0E+30) AND (ABS(inv12)<=3.0E+30) AND (ABS(inv22)<=3.0E+30)
        AND (ABS(xp)<=3.0E+30) AND (ABS(xq)<=3.0E+30)) THEN iStatus:=4; RETURN; END_IF;

    a[0]:=1.0; b[0]:=0.0; c[0]:=phi;
    a[1]:=-1.0; b[1]:=0.0; c[1]:=-plo;
    a[2]:=0.0; b[2]:=1.0; c[2]:=qhi;
    a[3]:=0.0; b[3]:=-1.0; c[3]:=-qlo;
    rhs:=rSRated*0.9238795325112867;
    a[4]:=1.0; b[4]:=0.0; c[4]:=rhs;
    a[5]:=0.7071067811865476; b[5]:=0.7071067811865476; c[5]:=rhs;
    a[6]:=0.0; b[6]:=1.0; c[6]:=rhs;
    a[7]:=-0.7071067811865476; b[7]:=0.7071067811865476; c[7]:=rhs;
    a[8]:=-1.0; b[8]:=0.0; c[8]:=rhs;
    a[9]:=-0.7071067811865476; b[9]:=-0.7071067811865476; c[9]:=rhs;
    a[10]:=0.0; b[10]:=-1.0; c[10]:=rhs;
    a[11]:=0.7071067811865476; b[11]:=-0.7071067811865476; c[11]:=rhs;
    n:=12;
    IF iv=0 THEN
        a[n]:=rSVP; b[n]:=rSVQ; c[n]:=rVMin-baseV; n:=n+1;
    ELSIF iv=1 THEN
        a[n]:=rSVP; b[n]:=rSVQ; c[n]:=rVMax-baseV; n:=n+1;
        a[n]:=-rSVP; b[n]:=-rSVQ; c[n]:=baseV-rVMin; n:=n+1;
    ELSE
        a[n]:=-rSVP; b[n]:=-rSVQ; c[n]:=baseV-rVMax; n:=n+1;
    END_IF;
    IF il=0 THEN
        a[n]:=gp; b[n]:=gq; c[n]:=rLoadingTarget-baseL; n:=n+1;
    ELSE
        a[n]:=-gp; b[n]:=-gq; c[n]:=baseL-rLoadingTarget; n:=n+1;
    END_IF;
    cp[0]:=xp; cq[0]:=xq; nc:=1;
    FOR i:=0 TO n-1 DO
        vp:=inv11*a[i]+inv12*b[i]; vq:=inv12*a[i]+inv22*b[i];
        denom:=a[i]*vp+b[i]*vq;
        IF denom>1.0E-20 THEN
            alpha:=(a[i]*xp+b[i]*xq-c[i])/denom;
            cp[nc]:=xp-alpha*vp; cq[nc]:=xq-alpha*vq; nc:=nc+1;
        END_IF;
    END_FOR;
    FOR i:=0 TO n-1 DO
        FOR j:=i+1 TO n-1 DO
            denom:=a[i]*b[j]-b[i]*a[j];
            IF ABS(denom)>0.000000000001 THEN
                cp[nc]:=(c[i]*b[j]-b[i]*c[j])/denom;
                cq[nc]:=(a[i]*c[j]-c[i]*a[j])/denom; nc:=nc+1;
            END_IF;
        END_FOR;
    END_FOR;
    FOR k:=0 TO nc-1 DO
        feasible:=(ABS(cp[k])<=3.0E+30) AND (ABS(cq[k])<=3.0E+30);
        IF feasible THEN diCandidateCount:=diCandidateCount+1; END_IF;
        px:=MIN(phi,MAX(plo,cp[k])); qx:=MIN(qhi,MAX(qlo,cq[k]));
        FOR i:=0 TO n-1 DO
            IF a[i]*px+b[i]*qx>c[i]+rTolerance THEN feasible:=FALSE; END_IF;
        END_FOR;
        IF feasible THEN
            vhat:=baseV+rSVP*px+rSVQ*qx; lhat:=baseL+gp*px+gq*qx;
            vlo:=MAX(rVMin-vhat,0.0); vhi:=MAX(vhat-rVMax,0.0);
            lover:=MAX(lhat-rLoadingTarget,0.0);
            cost:=wv*(vlo*vlo+vhi*vhi)+wl*lover*lover
                +rWEffort*(px*px/pscale2+qx*qx/qscale2)
                +rWSlew*((px-rPrevP)*(px-rPrevP)/pscale2+(qx-rPrevQ)*(qx-rPrevQ)/qscale2);
            IF NOT (ABS(cost)<=3.0E+30) THEN iStatus:=4; RETURN; END_IF;
            IF (NOT haveBest) OR (cost<rObjective) THEN
                haveBest:=TRUE; rObjective:=cost; rPcmd:=px; rQcmd:=qx;
                rVpred:=vhat; rLpred:=lhat;
                rVoltageViolation:=MAX(vlo,vhi); rLoadingViolation:=lover;
            END_IF;
        END_IF;
    END_FOR;
 END_FOR;
END_FOR;
IF haveBest THEN xValid:=TRUE; iStatus:=0; ELSE iStatus:=4; END_IF;
END_FUNCTION_BLOCK

PROGRAM MAIN
VAR
    candidate : FB_BESS_JOINT_PQ;
END_VAR
(* Offline example default is intentionally NOT an enabled application.
   Real integration must feed fresh qualified samples and confirmed setpoints. *)
candidate(xExecute:=FALSE,xInputValid:=FALSE);
END_PROGRAM
CONFIGURATION Config0
RESOURCE Res0 ON PLC
TASK sample (INTERVAL := T#200ms, PRIORITY := 0);
PROGRAM instance0 WITH sample : MAIN;
END_RESOURCE
END_CONFIGURATION
