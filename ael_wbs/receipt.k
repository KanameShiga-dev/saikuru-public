import ael
import ael.impl
import ael.ref

ael.Component("entry") {
    title = "RECEIPT boundary"
    statement = "RECEIPT@1: Read release evidence through integration."
    forbids = [ael.Forbid(ref.component("assets")) { reason = "Direct asset access bypasses the approved dependency path." }]
    uses = [ael.Use(ref.component("service")) { purpose = "Read release evidence through integration." }]
}
ael.Component("service") {
    title = "team_integration"
    statement = "Read release evidence through integration."
    uses = [ael.Use(ref.component("assets")) { purpose = "Validate bounded files." }]
}
ael.Component("assets") {
    title = "VM assets"
    statement = "Transfer files across the guest boundary."
}
impl.Bind(ref.component("entry")) { owns = [impl.glob("team_acceptance.py")] }
impl.Bind(ref.component("service")) { owns = [impl.glob("team_integration.py")] }
impl.Bind(ref.component("assets")) { owns = [impl.glob("team_vm_assets.py")] }
