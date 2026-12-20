import ael
import ael.impl
import ael.ref

ael.Component("entry") {
    title = "WBS request boundary"
    statement = "WBS-VM@1: use lifecycle controls for guest operations."
    forbids = [ael.Forbid(ref.component("assets")) { reason = "Direct asset access bypasses the WBS lifecycle." }]
    uses = [ael.Use(ref.component("lifecycle")) { purpose = "Authorize and supervise guest operations." }]
}
ael.Component("lifecycle") {
    title = "VM lifecycle"
    statement = "Supervise the assigned guest and collect results."
    uses = [ael.Use(ref.component("assets")) { purpose = "Transfer bounded job assets." }]
}
ael.Component("assets") {
    title = "VM assets"
    statement = "Transfer files across the guest boundary."
}
impl.Bind(ref.component("entry")) { owns = [impl.glob("team_shared_wbs.py")] }
impl.Bind(ref.component("lifecycle")) { owns = [impl.glob("team_vm.py")] }
impl.Bind(ref.component("assets")) { owns = [impl.glob("team_vm_assets.py")] }
