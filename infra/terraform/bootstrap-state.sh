#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || ! ${1:-} =~ ^[0-9]{12}$ ]]; then
  printf 'Usage: %s <dev-aws-account-id>\n' "$0" >&2
  exit 1
fi

account_id=$1
region=us-east-2
bucket="30x-banca-dev-${account_id}-${region}-tfstate"
export AWS_PAGER=""

caller_account=$(aws sts get-caller-identity --region "$region" --query Account --output text)
if [[ "$caller_account" != "$account_id" ]]; then
  printf 'Expected AWS account %s, found %s.\n' "$account_id" "$caller_account" >&2
  exit 1
fi

bucket_args=(--region "$region" --bucket "$bucket" --expected-bucket-owner "$account_id")

if ! head_result=$(aws s3api head-bucket "${bucket_args[@]}" 2>&1); then
  if [[ "$head_result" != *'(404)'* && "$head_result" != *'(NoSuchBucket)'* ]]; then
    printf '%s\n' "$head_result" >&2
    exit 1
  fi

  if ! create_result=$(aws s3api create-bucket --region "$region" --bucket "$bucket" \
    --create-bucket-configuration "LocationConstraint=$region" 2>&1); then
    if [[ "$create_result" != *'(BucketAlreadyOwnedByYou)'* ]]; then
      printf '%s\n' "$create_result" >&2
      exit 1
    fi
  fi
fi

bucket_region=$(aws s3api get-bucket-location "${bucket_args[@]}" --query LocationConstraint --output text)
if [[ "$bucket_region" != "$region" ]]; then
  printf 'Expected bucket region %s, found %s.\n' "$region" "$bucket_region" >&2
  exit 1
fi

aws s3api put-public-access-block "${bucket_args[@]}" --public-access-block-configuration \
  'BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true' >/dev/null

aws s3api put-bucket-encryption "${bucket_args[@]}" --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}' >/dev/null

versioning_status=$(aws s3api get-bucket-versioning "${bucket_args[@]}" --query Status --output text)
if [[ "$versioning_status" != Enabled ]]; then
  aws s3api put-bucket-versioning "${bucket_args[@]}" --versioning-configuration Status=Enabled >/dev/null
fi

printf '%s\n' "$bucket"
