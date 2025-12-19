terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

# --- VARIABLES (Configuration) ---
variable "aws_region" {
  description = "The AWS region to deploy to"
  default     = "ap-south-1"
}

variable "project_name" {
  description = "Project prefix for naming resources"
  default     = "ebs-triage"
}

provider "aws" {
  region = var.aws_region
}

# Used to ensure bucket names are globally unique
resource "random_id" "suffix" {
  byte_length = 4
}

# ==============================================================================
# 1. S3 BUCKETS
# ==============================================================================

# --- DATA BUCKET (JSONs) ---
resource "aws_s3_bucket" "data_bucket" {
  bucket        = "${var.project_name}-data-${random_id.suffix.hex}"
  force_destroy = true # Allows deleting bucket even if it contains files (Good for dev)
}

# Security: Block public access
resource "aws_s3_bucket_public_access_block" "data_bucket_block" {
  bucket = aws_s3_bucket.data_bucket.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Folder Structure
resource "aws_s3_object" "folders" {
  for_each = toset(["in/", "archive/", "error/", "out/"])
  
  bucket = aws_s3_bucket.data_bucket.id
  key    = each.value
}

# --- ATTACHMENT BUCKET (PDFs/Images) ---
resource "aws_s3_bucket" "attachment_bucket" {
  
  bucket        = "${var.project_name}-attachments-${random_id.suffix.hex}"
  force_destroy = true
}

# Security: Block public access
resource "aws_s3_bucket_public_access_block" "attachment_bucket_block" {
  bucket = aws_s3_bucket.attachment_bucket.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# ==============================================================================
# 2. DYNAMODB
# ==============================================================================

resource "aws_dynamodb_table" "incident_table" {
  name         = "EBS_Incident_Tracker"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "MPAN"
  range_key    = "IncidentDate"

  attribute {
    name = "MPAN"
    type = "S"
  }
  attribute {
    name = "IncidentDate"
    type = "S"
  }
}

# ==============================================================================
# 3. IAM ROLES & PERMISSIONS
# ==============================================================================

resource "aws_iam_role" "lambda_role" {
  name = "${var.project_name}_lambda_role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Action = "sts:AssumeRole"
      Effect = "Allow"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

# Basic Logging Permissions
resource "aws_iam_role_policy_attachment" "lambda_logs" {
  role       = aws_iam_role.lambda_role.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

# Custom Policy: S3, DynamoDB, Bedrock, Textract
resource "aws_iam_role_policy" "lambda_custom_permissions" {
  name = "${var.project_name}_permissions"
  role = aws_iam_role.lambda_role.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"]
        Resource = [
          aws_s3_bucket.data_bucket.arn,
          "${aws_s3_bucket.data_bucket.arn}/*",
          aws_s3_bucket.attachment_bucket.arn,
          "${aws_s3_bucket.attachment_bucket.arn}/*"
        ]
      },
      {
        Effect = "Allow"
        Action = "bedrock:InvokeModel"
        Resource = "*" # Bedrock requires * or specific model ARNs
      },
      {
        Effect = "Allow"
        Action = "textract:DetectDocumentText"
        Resource = "*"
      },
      {
        Effect = "Allow"
        Action = ["dynamodb:PutItem", "dynamodb:Query", "dynamodb:GetItem", "dynamodb:Scan"]
        Resource = aws_dynamodb_table.incident_table.arn
      }
    ]
  })
}

# ==============================================================================
# 4. LAMBDA FUNCTION
# ==============================================================================

data "archive_file" "lambda_zip" {
  type        = "zip"
  source_dir  = "${path.module}/lambda"
  output_path = "${path.module}/lambda_payload.zip"
}

resource "aws_lambda_function" "triage_function" {
  filename      = data.archive_file.lambda_zip.output_path
  function_name = "EBSSmartTriageFunction"
  role          = aws_iam_role.lambda_role.arn
  handler       = "triage.lambda_handler"
  runtime       = "python3.9" 
  timeout       = 120 # Increased to 2 mins because Textract/Bedrock can be slow
  memory_size   = 256 # Slightly more memory for image processing

  # BEST PRACTICE: Pass ALL resource names to code
  environment {
    variables = {
      ATTACHMENT_BUCKET = aws_s3_bucket.attachment_bucket.bucket
      DATA_BUCKET       = aws_s3_bucket.data_bucket.bucket
      DYNAMO_TABLE      = aws_dynamodb_table.incident_table.name
    }
  }

  source_code_hash = data.archive_file.lambda_zip.output_base64sha256
}

# ==============================================================================
# 5. S3 EVENT TRIGGER
# ==============================================================================

resource "aws_s3_bucket_notification" "bucket_notification" {
  bucket = aws_s3_bucket.data_bucket.id

  lambda_function {
    lambda_function_arn = aws_lambda_function.triage_function.arn
    events              = ["s3:ObjectCreated:*"]
    filter_prefix       = "in/"
    filter_suffix       = ".json"
  }
  
  # Terraform creates resources in parallel. We must ensure the permission 
  # exists BEFORE creating the notification, or S3 will reject it.
  depends_on = [aws_lambda_permission.allow_s3]
}

resource "aws_lambda_permission" "allow_s3" {
  statement_id  = "AllowExecutionFromS3"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.triage_function.function_name
  principal     = "s3.amazonaws.com"
  source_arn    = aws_s3_bucket.data_bucket.arn
}

# ==============================================================================
# 6. OUTPUTS (What you see after deploy)
# ==============================================================================

output "DEPLOY_REGION" {
  value = var.aws_region
}

output "DATA_BUCKET_NAME" {
  value = aws_s3_bucket.data_bucket.bucket
}

output "ATTACHMENT_BUCKET_NAME" {
  value = aws_s3_bucket.attachment_bucket.bucket
}

output "DYNAMODB_TABLE_NAME" {
  value = aws_dynamodb_table.incident_table.name
}

output "LAMBDA_FUNCTION_NAME" {
  value = aws_lambda_function.triage_function.function_name
}