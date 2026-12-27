# Has UI Automation open the menu of the slider in the window "Spoken", chooses its item, and closes the window. Nothing here moves the mouse or
# presses a key.
param([int]$id)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
# .NET's own classes for UI Automation can't open a menu, so this asks Windows' object by the places in its table that uiautomationclient.h has.
Add-Type -TypeDefinition @'
using System; using System.Runtime.InteropServices;
public static class Menus {
    delegate int FromWindow(IntPtr self, IntPtr window, out IntPtr element);
    delegate int WithValue(IntPtr self, int property, [MarshalAs(UnmanagedType.Struct)] object value, out IntPtr condition);
    delegate int First(IntPtr self, int scope, IntPtr condition, out IntPtr element);
    delegate int Show(IntPtr self);
    static T At<T>(IntPtr on, int place) { return (T)(object)Marshal.GetDelegateForFunctionPointer(Marshal.ReadIntPtr(Marshal.ReadIntPtr(on), place * IntPtr.Size), typeof(T)); }
    static void Check(int result) { Marshal.ThrowExceptionForHR(result); }
    // Opens the menu of the first element in the window that is of this type.
    public static void Open(int window, int type) {
        IntPtr all = Marshal.GetIUnknownForObject(Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("e22ad333-b25f-460c-83d0-0581107395c9"))));
        Guid automation = new Guid("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee"), third = new Guid("8471df34-aee0-4a01-a7de-7db9af12c296");
        IntPtr from, root, wanted, found, element;
        Check(Marshal.QueryInterface(all, ref automation, out from));
        Check(At<FromWindow>(from, 6)(from, new IntPtr(window), out root));
        Check(At<WithValue>(from, 23)(from, 30003, type, out wanted));
        Check(At<First>(root, 5)(root, 4, wanted, out found));
        Check(Marshal.QueryInterface(found, ref third, out element));
        Check(At<Show>(element, 91)(element));
    }
}
'@
$A = [System.Windows.Automation.AutomationElement]; $T = [System.Windows.Automation.TreeScope]; $C = [System.Windows.Automation.ControlType]
function By($property, $value) { New-Object System.Windows.Automation.PropertyCondition($property, $value) }
function Find($type) { foreach ($w in $A::RootElement.FindAll($T::Children, (By $A::ProcessIdProperty $id))) { $e = $w.FindFirst($T::Subtree, (By $A::ControlTypeProperty $type)); if ($e) { return $e } } }
function Wait($type) { for ($i = 0; $i -lt 60; $i++) { $e = Find $type; if ($e) { return $e }; Start-Sleep -Milliseconds 250 } }
$slider = Wait $C::Slider
if (-not $slider) { "no slider"; exit 1 }
function Value { $slider.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).Current.Value }
$window = $A::RootElement.FindFirst($T::Children, (By $A::ProcessIdProperty $id))
"before '$(Value)'"
[Menus]::Open($window.Current.NativeWindowHandle, $C::Slider.Id)
$item = Wait $C::MenuItem
if ($item) {
  "menu '$($item.Current.Name)'"
  $item.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
  for ($i = 0; $i -lt 40 -and ((Value) -eq "-6 dB" -or (Find $C::MenuItem)); $i++) { Start-Sleep -Milliseconds 250 }
} else { "no menu" }
"after '$(Value)', the menu is $(if (Find $C::MenuItem) { "open" } else { "closed" })"
$window.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern).Close()
