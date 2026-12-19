import pytest
from conftest import run_for

from regionpulse.api import API_FAULT_KEY
from regionpulse.experiment import ExperimentRefused


def start(ctl, scenario="single-api", region="region-a", duration=60):
    exp = ctl.draft(scenario, region, duration)
    approval = ctl.approve(exp, "operator-1")
    ctl.start(exp, approval["digest"])
    return exp


def test_t15a_refusals(lab, manifest):
    ctl = lab.controller
    with pytest.raises(ExperimentRefused):
        ctl.draft("delete-region", "region-a", 60)
    with pytest.raises(ExperimentRefused):
        ctl.draft("single-api", "eu-west-9", 60)
    with pytest.raises(ExperimentRefused):
        ctl.draft("single-api", "region-a", manifest.max_experiment_s + 1)
    with pytest.raises(ExperimentRefused):
        ctl.draft("single-api", "region-a", True)
    exp = ctl.draft("single-api", "region-a", 60)
    with pytest.raises(ExperimentRefused):
        ctl.start(exp, "sha256:none")  # not approved
    approval = ctl.approve(exp, "operator-1")
    with pytest.raises(ExperimentRefused):
        ctl.start(exp, "sha256:" + "0" * 64)  # wrong digest
    exp.duration_s = 300  # scope changed after approval
    with pytest.raises(ExperimentRefused):
        ctl.start(exp, approval["digest"])


def test_approval_expires(lab):
    ctl = lab.controller
    exp = ctl.draft("single-api", "region-a", 60)
    approval = ctl.approve(exp, "operator-1")
    lab.clock.advance(601)
    with pytest.raises(ExperimentRefused):
        ctl.start(exp, approval["digest"])
    assert exp.state == "ABORTED"


def test_one_experiment_at_a_time(lab):
    start(lab.controller)
    with pytest.raises(ExperimentRefused):
        start(lab.controller, "replication-pause", "region-b")


def test_t15b_fault_expires_by_itself_and_run_completes(lab):
    exp = start(lab.controller, duration=30)
    assert exp.state == "RUNNING" and lab.stores["region-a"].control_get(API_FAULT_KEY)
    run_for(lab, 31)  # the lab loop notices the expiry; nobody calls stop
    assert exp.state == "RECOVERING" and exp.activation["stopped_at"] == exp.activation["expires_at"]
    assert lab.stores["region-a"].control_get(API_FAULT_KEY) is None
    lab.controller.complete(exp, recovered=True)
    assert [t["state"] for t in exp.transitions] == ["DRAFT", "APPROVED", "RUNNING", "STOPPING", "RECOVERING",
                                                     "COMPLETED"]
    assert exp.activation["a0"] <= exp.activation["a1"]


def test_manual_stop(lab):
    exp = start(lab.controller, "replication-pause", "region-a", 120)
    assert lab.links["region-a"].paused()
    lab.controller.stop(exp)
    assert not lab.links["region-a"].paused() and exp.state == "RECOVERING"
    with pytest.raises(ExperimentRefused):
        lab.controller.stop(exp)
