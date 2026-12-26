# Looks at the list of the window "Songs" as a screen reader does, and has the keys go to a field that isn't seen yet.
param([int]$id)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing
Add-Type -Namespace Own -Name Windows -MemberDefinition '[DllImport("user32.dll")] public static extern bool PostMessageW(System.IntPtr window, uint message, System.IntPtr first, System.IntPtr second); [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(System.IntPtr window, out uint process); [StructLayout(LayoutKind.Sequential)] public struct State { public int size; public int flags; public System.IntPtr active, focus, capture, menu, move, caret; public int left, top, right, bottom; } [DllImport("user32.dll")] public static extern bool GetGUIThreadInfo(uint thread, ref State state); [DllImport("user32.dll")] public static extern System.IntPtr SetThreadDpiAwarenessContext(System.IntPtr context); [DllImport("user32.dll")] public static extern uint GetDpiForWindow(System.IntPtr window);'
# Pixels of the display, whatever its scale is.
[void][Own.Windows]::SetThreadDpiAwarenessContext([System.IntPtr](-4))
$A = [System.Windows.Automation.AutomationElement]; $T = [System.Windows.Automation.TreeScope]
function By($property, $value) { New-Object System.Windows.Automation.PropertyCondition($property, $value) }
$window = $null
for ($i = 0; $i -lt 40 -and -not $window; $i++) {
  $window = $A::RootElement.FindAll($T::Children, (By $A::ProcessIdProperty $id)) | Where-Object { $_.Current.Name -eq "Songs" } | Select-Object -First 1
  if (-not $window) { Start-Sleep -Milliseconds 250 }
}
if (-not $window) { "driver: no window"; exit 1 }
"dpi {0}" -f [Own.Windows]::GetDpiForWindow([System.IntPtr]$window.Current.NativeWindowHandle)
$walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
function Tell($element, $depth) {
  $c = $element.Current; $r = $c.BoundingRectangle; $w = $window.Current.BoundingRectangle
  "{0}{1} '{2}' at {3:0},{4:0} {5:0}x{6:0}{7}" -f (" " * $depth), $c.ControlType.ProgrammaticName.Replace("ControlType.", ""), $c.Name, ($r.X - $w.X), ($r.Y - $w.Y), $r.Width, $r.Height, ($(if ($c.IsKeyboardFocusable) { " takes keys" }) + $(if ($c.IsOffscreen) { " not seen" }))
  $child = $walker.GetFirstChild($element)
  while ($child -and $depth -lt 12) { Tell $child ($depth + 1); $child = $walker.GetNextSibling($child) }
}
function Of($kind, $name) {
  $both = New-Object System.Windows.Automation.AndCondition((By $A::ControlTypeProperty $kind), (By $A::NameProperty $name))
  $window.FindFirst($T::Descendants, $both)
}
$C = [System.Windows.Automation.ControlType]
"driver: the tree"; Tell $window 0
function Try-It($what, $do) { try { & $do; "driver: $what" } catch { "driver: $what failed: $($_.Exception.Message)" }; Start-Sleep -Milliseconds 1200 }
# What the screen has at the place of the window, with everything that is open over it.
function Shoot($name) {
  $r = $window.Current.BoundingRectangle
  $image = New-Object System.Drawing.Bitmap([int]$r.Width, [int]($r.Height + 120))
  $on = [System.Drawing.Graphics]::FromImage($image)
  $on.CopyFromScreen([int]$r.X, [int]$r.Y, 0, 0, $image.Size)
  $image.Save((Join-Path (Get-Location) "$name.png"), [System.Drawing.Imaging.ImageFormat]::Png)
  $on.Dispose(); $image.Dispose()
}
# The row with this name in a menu or a list that is open now.
function Row($kind, $name) {
  $all = New-Object System.Windows.Automation.AndCondition((By $A::ProcessIdProperty $id), (By $A::ControlTypeProperty $kind), (By $A::NameProperty $name))
  $row = $A::RootElement.FindFirst($T::Descendants, $all)
  if (-not $row) { throw "no row '$name' is open" }
  $row
}
# Tells the control with the keys that a key was pressed. The message goes to this window only.
function Press($key) {
  $process = [uint32]0; $top = [System.IntPtr]$window.Current.NativeWindowHandle
  $thread = [Own.Windows]::GetWindowThreadProcessId($top, [ref]$process)
  $state = New-Object Own.Windows+State; $state.size = [System.Runtime.InteropServices.Marshal]::SizeOf($state)
  [void][Own.Windows]::GetGUIThreadInfo($thread, [ref]$state)
  $to = $(if ($state.focus -ne [System.IntPtr]::Zero) { $state.focus } else { $top })
  [void][Own.Windows]::PostMessageW($to, 0x100, [System.IntPtr]$key, [System.IntPtr]1)
  [void][Own.Windows]::PostMessageW($to, 0x101, [System.IntPtr]$key, [System.IntPtr]0xC0000001L)
}
# The parts of the window that say which item of a set they are.
function Items { @($window.FindAll($T::Descendants, [System.Windows.Automation.Condition]::TrueCondition) | Where-Object { $_.GetCurrentPropertyValue($A::SizeOfSetProperty) -gt 0 }) }
Try-It "items with a place" {
  $items = Items
  if ($items.Count -eq 0) { throw "nothing in the window says which item it is" }
  $list = Of $C::List "Songs"
  if (-not $list) { throw "there is no list named Songs" }
  $items | Select-Object -First 4 | ForEach-Object { "  {0} '{1}' is {2} of {3}" -f $_.Current.ControlType.ProgrammaticName, $_.Current.Name, $_.GetCurrentPropertyValue($A::PositionInSetProperty), $_.GetCurrentPropertyValue($A::SizeOfSetProperty) }
}
Try-It "a field far below" {
  $field = Of $C::Edit "Field 30"
  if (-not $field) { throw "there is no Field 30" }
  $field.SetFocus(); Start-Sleep -Milliseconds 1500
  $r = $field.Current.BoundingRectangle; $w = $window.Current.BoundingRectangle
  "  Field 30 is at {0:0} of {1:0}" -f ($r.Y - $w.Y), $w.Height
  if ($r.Bottom -gt $w.Bottom -or $r.Y -lt $w.Y) { throw "it has the keys, but isn't seen" }
}
Try-It "the picture" { Shoot "screen-list" }
Try-It "window closed" { $window.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close() }
