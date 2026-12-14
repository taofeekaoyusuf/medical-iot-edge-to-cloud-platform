#!/bin/bash
set -euo pipefail
name=medical-iot-12
export KUBECONFIG="$PWD/.local/stage12/config"
context=kind-$name
node=$name-control-plane
network=medical-iot-stage11_default
chart=infrastructure/helm
k() { kubectl --context "$context" -n medical "$@"; }
case "$1" in
up)
  mkdir -p .local/stage12
  if ! kind get clusters | grep -Fxq "$name"; then
    kind create cluster --name "$name" --image kindest/node:v1.36.1 --kubeconfig "$KUBECONFIG" --wait 180s
  fi
  k get node "$node"
  make demo-build
  kind load docker-image medical-iot-demo:11 --name "$name"
  uv run --locked python demo/run.py kind-up
  bash "$0" install
  ;;
install)
  k get node "$node"
  if ! docker network inspect "$network" --format '{{range .Containers}}{{println .Name}}{{end}}' | grep -Fxq "$node"; then
    docker network connect --gw-priority -1 "$network" "$node"
  fi
  ip=$(docker inspect medical-iot-stage11-postgres-1 --format '{{(index .NetworkSettings.Networks "medical-iot-stage11_default").IPAddress}}')
  helm lint "$chart" --set-string endpoint="$ip"
  helm template workers "$chart" --set-string endpoint="$ip" >/dev/null
  k create namespace medical --dry-run=client -o yaml | k apply -f -
  base=.local/stage11/.local
  provision() {
    local role=$1
    shift
    k create secret generic "$role" "$@" --dry-run=client -o yaml | k apply -f -
  }
  provision processor --from-file="$base/processor/processor-redis-password" --from-file="$base/processor/processor-postgres-password"
  provision health --from-file="$base/health/redis-password" --from-file="$base/health/health-password"
  provision notifications --from-file="$base/health/notifications-password"
  helm upgrade --install workers "$chart" --kube-context "$context" -n medical --set-string endpoint="$ip" --wait --timeout 4m
  k get pods
  ;;
status) k get deployments,pods,services,endpointslices ;;
down)
  k get node "$node"
  helm uninstall workers --kube-context "$context" -n medical --wait --ignore-not-found
  k delete secret processor health notifications --ignore-not-found
  docker network disconnect "$network" "$node"
  make demo-down
  ;;
*) exit 2 ;;
esac
