import ael
import ael.impl
import ael.ref

ael.Component("entry") {
    title = "QUEUE boundary"
    statement = "QUEUE@1: Resolve conflicts through change analysis."
    forbids = [ael.Forbid(ref.component("assets")) { reason = "Direct asset access bypasses the approved dependency path." }]
    uses = [ael.Use(ref.component("service")) { purpose = "Resolve conflicts through change analysis." }]
}
ael.Component("service") {
    title = "team_changes"
    statement = "Resolve conflicts through change analysis."
    uses = [ael.Use(ref.component("assets")) { purpose = "Validate bounded files." }]
}
ael.Component("assets") {
    title = "VM assets"
    statement = "Transfer files across the guest boundary."
}
impl.Bind(ref.component("entry")) { owns = [impl.glob("team_vm_queue.py")] }
impl.Bind(ref.component("service")) { owns = [impl.glob("team_changes.py")] }
impl.Bind(ref.component("assets")) { owns = [impl.glob("team_vm_assets.py")] }
