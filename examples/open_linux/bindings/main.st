(* 本机内存任务，周期 T#20ms，不使用 RETAIN。计数单位为次。
   Delta 取 1..2147483640，示例为 1。CountN 初值 0。
   以整段亮灭周期为界回绕，先比较剩余容量，避免 DINT 加法溢出。
   步长无效时保持计数。返回值与调用者的读写参数同步。 *)
FUNCTION Advance : DINT
VAR_INPUT Delta : DINT; END_VAR
VAR_IN_OUT CountN : DINT; END_VAR
IF (Delta > 0) AND (Delta <= 2147483640) THEN
    IF CountN > (2147483640 - Delta) THEN
        CountN := CountN - (2147483640 - Delta);
    ELSE
        CountN := CountN + Delta;
    END_IF;
END_IF;
Advance := CountN;
END_FUNCTION

(* 每扫调用一次。Tick 为本次计数，正常范围 1..2147483640。
   Lamp 初值 FALSE，逢 10 的倍数翻转，其余扫描保留原状态。
   LastTick 初值 0，输出本次实际收到的计数。 *)
FUNCTION_BLOCK Blink
VAR_INPUT Tick : DINT; END_VAR
VAR_IN_OUT Lamp : BOOL; END_VAR
VAR_OUTPUT LastTick : DINT := 0; END_VAR
IF (Tick MOD 10) = 0 THEN
    Lamp := NOT Lamp;
END_IF;
LastTick := Tick;
END_FUNCTION_BLOCK

PROGRAM MAIN
VAR_OUTPUT
    COUNTER : DINT := 0;
    HEARTBEAT : BOOL := FALSE;
    Last : DINT := 0;
END_VAR
VAR
    StepN : DINT := 0;
    Indicator : Blink;
    (* 备用读写目标，便于在草稿中改变参数绑定。 *)
    SpareCount : DINT := 0;
    SpareLamp : BOOL := FALSE;
END_VAR
StepN := Advance(1, COUNTER);
Indicator(Tick := StepN, Lamp := HEARTBEAT, LastTick => Last);
END_PROGRAM

CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
