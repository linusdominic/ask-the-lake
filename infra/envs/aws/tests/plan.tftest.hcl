# Plans the whole production root against a mocked AWS provider: no credentials, no
# network. It proves the root is plannable and checks what is generated from
# governance/policy.yaml and semantic/*.yaml.
#
#   make tf-test

mock_provider "aws" {
  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }

  mock_data "aws_region" {
    defaults = {
      region = "us-east-1"
    }
  }
}

variables {
  aws_account_id     = "123456789012"
  image_tag          = "test"
  bedrock_model_id   = "example.model-v1:0"
  bedrock_model_arns = ["arn:aws:bedrock:us-east-1::foundation-model/example.model-v1:0"]
  lake_admin_arns    = ["arn:aws:iam::123456789012:role/deployer"]
}

run "plan" {
  command = plan

  assert {
    condition     = length(module.governance.data_cells_filters) == 26
    error_message = "Expected one data cells filter per (group, table) in the policy file: 4 regional groups x 4 tables, plus 2 groups x 5 tables."
  }

  assert {
    condition     = module.governance.data_cells_filters["analysts-west-loans"].row_filter == "region = 'West'"
    error_message = "A regional group's filter must carry its row filter."
  }

  assert {
    condition     = join(",", module.governance.data_cells_filters["analysts-west-borrowers"].excluded_columns) == "date_of_birth,email,first_name,last_name,phone,ssn,street_address"
    error_message = "A group without the pii class must have every restricted borrower column excluded."
  }

  assert {
    condition     = module.governance.data_cells_filters["finance-borrowers"].row_filter == null && length(module.governance.data_cells_filters["finance-borrowers"].excluded_columns) == 7
    error_message = "Finance sees every row and no borrower identifiers."
  }

  assert {
    condition     = module.governance.data_cells_filters["compliance-borrowers"].row_filter == null && length(module.governance.data_cells_filters["compliance-borrowers"].excluded_columns) == 0
    error_message = "Compliance sees every row and every column."
  }

  assert {
    condition     = !contains(keys(module.governance.data_cells_filters), "analysts-west-hardship_plans")
    error_message = "Regional analysts are not granted hardship_plans, so there must be no filter to grant."
  }

  assert {
    condition     = length(module.governance.query_role_arns) == 6
    error_message = "Expected one query role per data group."
  }

  assert {
    condition     = join(",", module.lake.table_names) == "borrowers,branches,hardship_plans,loans,payments"
    error_message = "The Glue tables must be the tables of the semantic layer."
  }

  assert {
    condition     = module.lake.lake_bucket == "ask-the-lake-prod-lake-123456789012"
    error_message = "Bucket names carry the account id."
  }
}
