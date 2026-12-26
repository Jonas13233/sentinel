(* SENTINEL LIBRARY Grund 1.0.0 *)
FUNCTION Grund_Frei_V1_0_0 : BOOL
VAR_INPUT Start : BOOL; Sperre : BOOL; END_VAR
Grund_Frei_V1_0_0 := Start AND NOT Sperre;
END_FUNCTION

FUNCTION_BLOCK Grund_Merker_V1_0_0
VAR_INPUT Setzen : BOOL; Loeschen : BOOL; END_VAR
VAR_OUTPUT Aktiv : BOOL; END_VAR
Aktiv := Grund_Frei_V1_0_0(Start := Aktiv OR Setzen, Sperre := Loeschen);
END_FUNCTION_BLOCK
