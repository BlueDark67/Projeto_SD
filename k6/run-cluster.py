"""Run k6 as a Job in an isolated Kubernetes namespace."""
import argparse
import json
import secrets
import subprocess
import time
from pathlib import Path

import yaml


HERE = Path(__file__).resolve().parent
K8S = HERE.parent / "k8s"


def manifests(namespace, services):
    for service in services:
        for path in sorted((K8S / service).glob("*.yaml")):
            for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
                # Only namespaced resources. Use ephemeral storage for this run.
                if not doc or doc["kind"] not in {
                    "Deployment", "StatefulSet", "Service", "NetworkPolicy", "ConfigMap",
                    "ServiceAccount", "Role", "RoleBinding",
                }:
                    continue
                doc["metadata"]["namespace"] = namespace
                configure(doc, service, namespace)
                yield doc


def configure(doc, service, namespace):
    kind = doc["kind"]
    if kind == "Service" and doc["spec"].get("type") == "NodePort":
        doc["spec"]["type"] = "ClusterIP"
        for port in doc["spec"]["ports"]:
            port.pop("nodePort", None)
    if kind == "ConfigMap" and service == "inventory":
        doc["data"]["INVENTORY_MIN_TICKETS"] = "20000"
    if kind == "NetworkPolicy" and service in ("payment", "inventory"):
        doc["spec"]["ingress"][0]["from"].append({"podSelector": {"matchLabels": {"app": "k6"}}})
    if kind == "RoleBinding":
        doc["subjects"][0]["namespace"] = namespace
    if kind == "ConfigMap" and service == "prometheus":
        config = yaml.safe_load(doc["data"]["prometheus.yml"])
        # Node discovery requires cluster-wide privileges. Only scrape this test.
        jobs = {job["job_name"]: job for job in config["scrape_configs"]}
        jobs.pop("cadvisor", None)
        jobs["ticketmei-pods"]["kubernetes_sd_configs"][0]["namespaces"]["names"] = [namespace]
        jobs["rabbitmq"]["static_configs"][0]["targets"] = ["rabbitmq:15692"]
        config["scrape_configs"] = list(jobs.values())
        doc["data"]["prometheus.yml"] = yaml.safe_dump(config)
    if kind in ("Deployment", "StatefulSet"):
        pod = doc["spec"]["template"]["spec"]
        for volume in pod.get("volumes", []):
            if volume.pop("persistentVolumeClaim", None):
                volume["emptyDir"] = {}
        if service == "rabbitmq":
            doc["spec"].pop("volumeClaimTemplates")
            doc["spec"].pop("persistentVolumeClaimRetentionPolicy", None)
            pod["volumes"].append({"name": "data", "emptyDir": {}})


def credentials():
    password = secrets.token_hex(16)
    yield {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "rabbitmq-credentials"},
           "stringData": {"username": "loadtest", "password": password}}
    yield {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "rabbitmq-connection"},
           "stringData": {"RABBITMQ_URL": f"amqp://loadtest:{password}@rabbitmq:5672/"}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--suite", choices=["all", "part1", "resilience", "saga"], default="all")
    group.add_argument("--test", choices=["events", "orders", "rate-limit", "queue-burst", "circuit-breaker", "saga"])
    parser.add_argument("--context", default="docker-desktop")
    parser.add_argument("--order-image")
    parser.add_argument("--payment-image")
    args = parser.parse_args()
    namespace = "ticketmei-k6-" + secrets.token_hex(5)
    kubectl = ["kubectl", "--context", args.context]

    def run(*command, data=None, capture=False):
        return subprocess.run(
            [*kubectl, "-n", namespace, *command], check=True,
            input=json.dumps(data).encode() if data else None,
            stdout=subprocess.PIPE if capture else None,
        ).stdout

    subprocess.run([*kubectl, "create", "namespace", namespace], check=True)
    try:
        # Catalog seeds Inventory, and Notification connects to RabbitMQ on startup.
        resources = list(credentials())
        for group in (("rabbitmq", "redis", "catalog", "payment", "prometheus", "grafana"),
                      ("inventory", "notification", "order", "gateway")):
            resources.extend(manifests(namespace, group))
            for resource in resources:
                if resource["kind"] == "Deployment":
                    image = {"order": args.order_image, "payment": args.payment_image}.get(resource["metadata"]["name"])
                    if image:
                        resource["spec"]["template"]["spec"]["containers"][0]["image"] = image
            run("create", "-f", "-", data={"apiVersion": "v1", "kind": "List", "items": resources})
            run("wait", "--for=condition=Available", "deployment", "--all", "--timeout=240s")
            run("rollout", "status", "statefulset/rabbitmq", "--timeout=240s")
            resources = []
        print(f"kubectl --context {args.context} -n {namespace} port-forward svc/grafana 3300:3000", flush=True)
        scripts = sorted(HERE.glob("*.js"))
        run("create", "configmap", "k6-script", *(f"--from-file={path}" for path in scripts))
        entry = args.test or "load-test"
        job = yaml.safe_load((HERE / "job.yaml").read_text(encoding="utf-8"))
        container = job["spec"]["template"]["spec"]["containers"][0]
        container["args"] = ["run", "--quiet", "-e", f"SUITE={args.suite}", f"/scripts/{entry}.js"]
        run("create", "-f", "-", data=job)
        run("logs", "-f", "job/k6", "--pod-running-timeout=120s")
        for _ in range(30):
            pod = json.loads(run("get", "pods", "-l", "job-name=k6", "-o", "json", capture=True))["items"][0]
            result = pod["status"]["containerStatuses"][0]["state"].get("terminated")
            if result:
                return result["exitCode"]
            time.sleep(1)
        raise RuntimeError("Missing k6 exit status")
    finally:
        subprocess.run([*kubectl, "delete", "namespace", namespace, "--wait=false"], check=True)


if __name__ == "__main__":
    raise SystemExit(main())
