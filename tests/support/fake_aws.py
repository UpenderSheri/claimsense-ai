"""A tiny fake of the `aws` CLI for testing the deploy/evidence scripts offline.

Implements only the commands those scripts use. Each --profile is a separate
fake account: state file FAKE_AWS_STATE.<profile>, account ID from
FAKE_AWS_ACCOUNTS ({"profile": "123..."}). Every argv is appended to
FAKE_AWS_LOG (so tests can prove no secret ever appears on a command line);
the AWS_* variable names the CLI saw go to FAKE_AWS_ENV_LOG. Errors are printed the way the
real CLI prints them: "An error occurred (Code) when calling ...".
Forced failures: state["fail"] = {"lambda create-function": ["Code", "message"]};
one-off failures: state["fail_once"] = {...} (removed after the first hit).
"""

import json
import os
import sys
from pathlib import Path

args = [a for a in sys.argv[1:]]
for flag in ("--no-cli-pager",):
    while flag in args:
        args.remove(flag)
PROFILE = REGION = None
for flag in ("--profile", "--region"):
    if flag in args:
        i = args.index(flag)
        value = args[i + 1]
        del args[i:i + 2]
        if flag == "--profile":
            PROFILE = value
        else:
            REGION = value

# One fake "AWS account" per profile: separate state file and account ID.
ACCOUNT = json.loads(os.environ.get("FAKE_AWS_ACCOUNTS", "{}")).get(PROFILE, "123456789012")
URL = f"https://{ACCOUNT[-4:]}abcxyz.lambda-url.{REGION or 'us-east-1'}.on.aws/"

with open(os.environ["FAKE_AWS_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
if os.environ.get("FAKE_AWS_ENV_LOG"):
    with open(os.environ["FAKE_AWS_ENV_LOG"], "a") as log:
        log.write(json.dumps(sorted(k for k in os.environ if k.startswith("AWS_"))) + "\n")

state_path = Path(os.environ["FAKE_AWS_STATE"] + (f".{PROFILE}" if PROFILE else ""))
state = json.loads(state_path.read_text()) if state_path.exists() else {}
for key in ("ssm", "roles", "attached", "inline", "log_groups", "functions", "urls", "policies", "concurrency"):
    state.setdefault(key, {})


def save():
    state_path.write_text(json.dumps(state))


def opt(name, default=None):
    return args[args.index(name) + 1] if name in args else default


def out(value=""):
    save()
    if value != "":
        print(value if isinstance(value, str) else json.dumps(value))
    sys.exit(0)


def fail(code, message="fake error"):
    save()
    sys.stderr.write(f"\nAn error occurred ({code}) when calling the Operation operation: {message}\n")
    sys.exit(254)


service, operation = args[0], args[1]
forced = state.get("fail", {}).get(f"{service} {operation}")
if forced:
    fail(*forced)
once = state.get("fail_once", {}).pop(f"{service} {operation}", None)
if once:
    fail(*once)

if (service, operation) == ("sts", "get-caller-identity"):
    arn = state.get("caller_arn") or f"arn:aws:sts::{ACCOUNT}:assumed-role/AWSReservedSSO_ClaimSenseDeployer_1a2b/dev"
    if opt("--output") == "json":
        out({"Account": ACCOUNT, "Arn": arn, "UserId": "AROAEXAMPLE:dev"})
    out(ACCOUNT)

if service == "ssm":
    name = opt("--name")
    if operation == "get-parameter":
        if name not in state["ssm"]:
            fail("ParameterNotFound")
        parameter = state["ssm"][name]
        out(parameter["value"] if "--with-decryption" in args else parameter["type"])
    if operation == "put-parameter":
        path = opt("--cli-input-json").removeprefix("file://")
        request = json.loads(Path(path).read_text())
        state.setdefault("put_parameter_file_modes", []).append(oct(os.stat(path).st_mode & 0o777))
        if request["Name"] in state["ssm"] and not request.get("Overwrite"):
            fail("ParameterAlreadyExists")
        state["ssm"][request["Name"]] = {"type": request["Type"], "value": request["Value"]}
        out(json.dumps({"Version": 1}))
    if operation == "describe-parameters":
        out([{"Name": n, "Type": p["type"]} for n, p in state["ssm"].items()])

if service == "iam":
    role = opt("--role-name")
    if operation == "get-role":
        if role not in state["roles"]:
            fail("NoSuchEntity")
        out(state["roles"][role])
    if operation == "create-role":
        state["roles"][role] = f"arn:aws:iam::{ACCOUNT}:role/{role}"
        out(state["roles"][role])
    if operation == "attach-role-policy":
        state["attached"].setdefault(role, [])
        if opt("--policy-arn") not in state["attached"][role]:
            state["attached"][role].append(opt("--policy-arn"))
        out()
    if operation == "put-role-policy":
        state["inline"][f"{role}/{opt('--policy-name')}"] = json.loads(opt("--policy-document"))
        out()
    if operation == "list-attached-role-policies":
        out([p.rsplit("/", 1)[-1] for p in state["attached"].get(role, [])])
    if operation == "get-role-policy":
        out(state["inline"].get(f"{role}/{opt('--policy-name')}", {}))

if service == "logs":
    group = opt("--log-group-name") or opt("--log-group-name-prefix")
    if operation == "describe-log-groups":
        if "--query" in args and "logGroupName==" in opt("--query"):
            out(group if group in state["log_groups"] else "")
        out([{"Name": g, "RetentionDays": r} for g, r in state["log_groups"].items()])
    if operation == "create-log-group":
        if group in state["log_groups"]:
            fail("ResourceAlreadyExistsException")
        state["log_groups"][group] = None
        out()
    if operation == "put-retention-policy":
        state["log_groups"][group] = int(opt("--retention-in-days"))
        out()
    if operation == "filter-log-events":
        source = os.environ.get("FAKE_AWS_LOG_EVENTS")
        lines = Path(source).read_text().splitlines() if source else []
        pattern = opt("--filter-pattern")
        request_id = pattern.split('"')[1]
        events = [{"message": line} for line in lines
                  if line.startswith("{") and json.loads(line).get("request_id") == request_id]
        out({"events": events})

if service == "lambda":
    function = opt("--function-name")
    if operation == "get-layer-version-by-arn":
        if "--query" in args and "CodeSize" in opt("--query") and "{" not in opt("--query"):
            out("4500000")
        out({"Arn": opt("--arn"), "CodeSize": 4500000})
    if operation == "get-function":
        if function not in state["functions"]:
            fail("ResourceNotFoundException")
        out(f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:{function}")
    if operation in ("create-function", "update-function-configuration"):
        if operation == "create-function" and function in state["functions"]:
            fail("ResourceConflictException")
        config = state["functions"].setdefault(function, {})
        for flag in ("--runtime", "--handler", "--role", "--timeout", "--memory-size", "--layers",
                     "--architectures"):
            if flag in args:
                config[flag] = opt(flag)
        if "--environment" in args:
            config["environment"] = json.loads(opt("--environment"))["Variables"]
        config["updates"] = config.get("updates", 0) + 1
        out(json.dumps({"FunctionName": function}))
    if operation == "update-function-code":
        state["functions"][function]["code_updates"] = state["functions"][function].get("code_updates", 0) + 1
        out(json.dumps({"FunctionName": function}))
    if operation == "wait":
        out()
    if operation == "get-function-configuration":
        if function not in state["functions"]:
            fail("ResourceNotFoundException")
        config = state["functions"][function]
        out({"FunctionName": function, "Runtime": config.get("--runtime"), "Handler": config.get("--handler"),
             "Architectures": [config.get("--architectures", "x86_64")], "MemorySize": 512, "Timeout": 30,
             "Layers": [{"Arn": config.get("--layers")}],
             "Environment": {"Variables": config.get("environment", {})}, "LastUpdateStatus": "Successful"})
    if operation == "put-function-concurrency":
        state["concurrency"][function] = int(opt("--reserved-concurrent-executions"))
        out()
    if operation == "get-function-concurrency":
        # state["concurrency_readback"] simulates AWS reporting a different value.
        out({"ReservedConcurrentExecutions": state.get("concurrency_readback", state["concurrency"].get(function))})
    if operation == "get-function-url-config":
        if function not in state["urls"]:
            fail("ResourceNotFoundException")
        query = opt("--query")
        if query == "[FunctionUrl,AuthType]":
            out(f"{state['urls'][function]}\tNONE")
        if query == "FunctionUrl":
            out(state["urls"][function])
        out({"Url": state["urls"][function], "AuthType": "NONE"})
    if operation == "create-function-url-config":
        state["urls"][function] = URL
        out(URL)
    if operation == "get-policy":
        if not state["policies"].get(function):
            fail("ResourceNotFoundException")
        out(json.dumps({"Statement": [{"Sid": sid} for sid in state["policies"][function]]}))
    if operation == "add-permission":
        sids = state["policies"].setdefault(function, [])
        if opt("--statement-id") in sids:
            fail("ResourceConflictException")
        sids.append(opt("--statement-id"))
        out()

fail("FakeNotImplemented", " ".join(args[:2]))
