# Works the controls of the window "Sound" through UI Automation, as a screen reader does, and prints what that sees.
param([int]$id)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing
Add-Type -Namespace Own -Name Windows -MemberDefinition '[DllImport("user32.dll")] public static extern bool PostMessageW(System.IntPtr window, uint message, System.IntPtr first, System.IntPtr second); [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(System.IntPtr window, out uint process); [StructLayout(LayoutKind.Sequential)] public struct State { public int size; public int flags; public System.IntPtr active, focus, capture, menu, move, caret; public int left, top, right, bottom; } [DllImport("user32.dll")] public static extern bool GetGUIThreadInfo(uint thread, ref State state); [DllImport("user32.dll")] public static extern System.IntPtr SetThreadDpiAwarenessContext(System.IntPtr context); [DllImport("user32.dll")] public static extern uint GetDpiForWindow(System.IntPtr window);'
# Pixels of the display, whatever its scale is.
[void][Own.Windows]::SetThreadDpiAwarenessContext([System.IntPtr](-4))
$A = [System.Windows.Automation.AutomationElement]; $T = [System.Windows.Automation.TreeScope]
function By($property, $value) { New-Object System.Windows.Automation.PropertyCondition($property, $value) }
$window = $null
for ($i = 0; $i -lt 40 -and -not $window; $i++) {
  $window = $A::RootElement.FindAll($T::Children, (By $A::ProcessIdProperty $id)) | Where-Object { $_.Current.Name -eq "Sound" } | Select-Object -First 1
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
$Range = [System.Windows.Automation.RangeValuePattern]::Pattern; $Open = [System.Windows.Automation.ExpandCollapsePattern]::Pattern
$Push = [System.Windows.Automation.InvokePattern]::Pattern
# The sample has opened this one as a click with the right button does. No key was pressed before it.
Try-It "menu without a key" {
  $row = $null
  for ($i = 0; $i -lt 40 -and -not $row; $i++) { try { $row = Row $C::MenuItem "Reset Sound" } catch { Start-Sleep -Milliseconds 250 } }
  if (-not $row) { "  what is open:"; Tell $window 0; throw "no row 'Reset Sound' is open" }
  Start-Sleep -Milliseconds 1500; Shoot "screen-menu-without-key"
  $row.GetCurrentPattern($Push).Invoke(); Start-Sleep -Milliseconds 1200
}
"driver: the tree"; Tell $window 0
Try-It "slider to 40%" { (Of $C::Slider "Volume").GetCurrentPattern($Range).SetValue(0.4) }
Try-It "switch pressed" { (Of $C::Button "Start Muted").GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Toggle() }
Try-It "name typed" { (Of $C::Edit "Name").GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue("Attic") }
Try-It "picker opened" { (Of $C::ComboBox "Output Device").GetCurrentPattern($Open).Expand(); Start-Sleep -Milliseconds 700; Shoot "screen-picker" }
Try-It "Headphones chosen" { (Row $C::ListItem "Headphones").GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Select() }
Try-It "picker closed" { (Of $C::ComboBox "Output Device").GetCurrentPattern($Open).Collapse(); Start-Sleep -Milliseconds 1200 }
Try-It "reset pressed" { (Of $C::Button "Reset Sound").GetCurrentPattern($Push).Invoke() }
Try-It "slider to 55%" { $slider = Of $C::Slider "Volume"; $slider.GetCurrentPattern($Range).SetValue(0.55); $slider.SetFocus() }
Try-It "menu opened" { Press 0x5D; Start-Sleep -Milliseconds 700; [void](Row $C::MenuItem "Reset Sound"); Start-Sleep -Milliseconds 1500; Shoot "screen-menu" }
Try-It "row of the menu chosen" { (Row $C::MenuItem "Reset Sound").GetCurrentPattern($Push).Invoke(); Start-Sleep -Milliseconds 1200 }
Try-It "window closed" { $window.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close() }
