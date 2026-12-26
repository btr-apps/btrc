# Asks UI Automation for the slider of the window "Spoken" as a screen reader does, changes its value with the button, and closes the window.
param([int]$id)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
# UI Automation tells of a change on a thread of its own, on which PowerShell can't run a block. So this is C#.
Add-Type -ReferencedAssemblies UIAutomationClient, UIAutomationTypes, WindowsBase -TypeDefinition @'
using System.Windows.Automation;
public static class Heard {
    public static readonly System.Collections.Concurrent.ConcurrentQueue<string> Texts = new System.Collections.Concurrent.ConcurrentQueue<string>();
    public static void Listen(AutomationElement at) {
        Automation.AddAutomationPropertyChangedEventHandler(at, TreeScope.Element, (from, change) => Texts.Enqueue("" + change.NewValue), ValuePattern.ValueProperty);
    }
}
'@
$A = [System.Windows.Automation.AutomationElement]; $T = [System.Windows.Automation.TreeScope]; $C = [System.Windows.Automation.ControlType]
$Value = [System.Windows.Automation.ValuePattern]; $Range = [System.Windows.Automation.RangeValuePattern]
function By($property, $value) { New-Object System.Windows.Automation.PropertyCondition($property, $value) }
$window = $null; $slider = $null
for ($i = 0; $i -lt 120 -and -not $slider; $i++) {
  $window = $A::RootElement.FindFirst($T::Children, (By $A::ProcessIdProperty $id))
  if ($window) { $slider = $window.FindFirst($T::Descendants, (By $A::ControlTypeProperty $C::Slider)) }
  if (-not $slider) { Start-Sleep -Milliseconds 250 }
}
if (-not $slider) { "no slider"; exit 1 }
function Tell { "slider '{0}', value '{1}', number {2}" -f $slider.Current.Name, $slider.GetCurrentPattern($Value::Pattern).Current.Value, [Math]::Round($slider.GetCurrentPattern($Range::Pattern).Current.Value, 3) }
Tell
[Heard]::Listen($slider)
$window.FindFirst($T::Descendants, (By $A::ControlTypeProperty $C::Button)).GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
for ($i = 0; $i -lt 40 -and [Heard]::Texts.Count -eq 0; $i++) { Start-Sleep -Milliseconds 250 }
if ([Heard]::Texts.Count) { "told '$([Heard]::Texts.ToArray()[0])'" } else { "told nothing" }
Tell
$window.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
