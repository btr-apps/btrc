# Presses the buttons of the questions of the window "Asking" through UI Automation, which says which one is next.
# The first question is saved as asking.png, as the window draws it into a picture. The window goes on by itself then. Nothing here moves the mouse or presses a key.
param([int]$id)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing
Add-Type -Name Windows -Namespace Asking -MemberDefinition '[DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr window, IntPtr into, int how);'
$A = [System.Windows.Automation.AutomationElement]; $T = [System.Windows.Automation.TreeScope]; $C = [System.Windows.Automation.ControlType]
function By($property, $value) { New-Object System.Windows.Automation.PropertyCondition($property, $value) }
function Seen($kind) { foreach ($w in $A::RootElement.FindAll($T::Children, (By $A::ProcessIdProperty $id))) { foreach ($e in $w.FindAll($T::Subtree, (By $A::ControlTypeProperty $kind))) { $e } } }
function Button($name) { Seen $C::Button | Where-Object { $_.Current.Name -eq $name -and $_.Current.IsEnabled } | Select-Object -First 1 }
function IsNext($name) { @(Seen $C::Text | Where-Object { $_.Current.Name -eq "press $name" }).Count -gt 0 }
function Until($there) { for ($i = 0; $i -lt 80; $i++) { if (& $there) { return }; Start-Sleep -Milliseconds 250 } }
$answers = "Save", "Don't Save", "Cancel"
Until { (IsNext "Don't Save") -and (Button "Don't Save") }
# The dialog moves in for a moment.
Start-Sleep -Milliseconds 800
$window = $A::RootElement.FindFirst($T::Children, (By $A::ProcessIdProperty $id))
$place = $window.Current.BoundingRectangle
$picture = New-Object System.Drawing.Bitmap([int]$place.Width, [int]$place.Height)
$drawing = [System.Drawing.Graphics]::FromImage($picture); $into = $drawing.GetHdc()
[void][Asking.Windows]::PrintWindow([IntPtr]$window.Current.NativeWindowHandle, $into, 2)
$drawing.ReleaseHdc($into); $picture.Save((Join-Path (Get-Location) "asking.png"))
$words = Seen $C::Text | ForEach-Object { $_.Current.Name }
$shown = foreach ($each in "Save the changes?", "They're lost if you don't.") { if ($words -contains $each) { "'" + $each + "'" } else { "no text" } }
$ordered = Seen $C::Button | Where-Object { $answers -contains $_.Current.Name } | Sort-Object { $_.Current.BoundingRectangle.X } | ForEach-Object { "'" + $_.Current.Name + "'" }
"asked $($shown -join ', '), with $($ordered -join ', ')"
foreach ($name in "Don't Save", "Cancel", "Save") {
  Until { (IsNext $name) -and (Button $name) }
  $button = Button $name
  if (-not $button) { "no button '$name'"; break }
  $button.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
  "pressed $name"
}
