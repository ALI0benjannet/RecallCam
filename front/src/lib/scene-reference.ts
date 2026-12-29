export function sceneActions(
  saved: string | null | undefined,
  text: string,
  editable: boolean,
  recordingId: string | undefined,
  pending: "load" | "generate" | "save" | null,
  conflict: boolean,
) {
  const value = text.trim();
  const dirty = value !== (saved ?? "");
  const clearing = !!saved && !value;
  const disabled = !editable || !recordingId || !!pending || conflict || saved === undefined;
  return {
    dirty,
    clearing,
    disabled,
    canSave: !disabled && dirty && (clearing || (value.length > 0 && value.length <= 2000)),
  };
}
