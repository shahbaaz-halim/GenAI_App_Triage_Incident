import streamlit as st
import boto3
import json
import os
import uuid

# --- CONFIGURATION ---
# REPLACE THESE WITH YOUR ACTUAL BUCKET NAMES FROM TERRAFORM OUTPUT
# (Or check AWS Console > S3)
DATA_BUCKET = "ebs-triage-data-7b3aa17c"        # Replace with your actual Data bucket name
ATTACHMENT_BUCKET = "ebs-triage-attachments-7b3aa17c" # Replace with your actual Attachment bucket name

s3 = boto3.client('s3')

st.set_page_config(page_title="EBS Customer Portal", page_icon="⚡")

st.title("⚡ EBS Business Solutions")
st.subheader("Report an Incident")

# --- FORM ---
with st.form("incident_form"):
    account_number = st.text_input("Account Number", placeholder="e.g., 1234567890")        
    mpan_mprn = st.text_input("MPAN (Meter Point Administration Number)", placeholder="e.g., 13 digit MPAN/MPRN 1234567890123")
    subject = st.text_input("Subject", placeholder="Brief summary of the issue")
    description = st.text_area("Detailed Description", height=150)
    
    uploaded_file = st.file_uploader("Attach Evidence (PDF/Image)", type=['pdf', 'png', 'jpg'])
    
    submitted = st.form_submit_button("Submit Incident")

    if submitted:
        if not subject or not description:
            st.error("Please fill in Subject and Description.")
        else:
            incident_id = str(uuid.uuid4())
            attachment_key = None

            # 1. Upload Attachment (if any)
            if uploaded_file:
                attachment_key = f"{incident_id}_{uploaded_file.name}"
                try:
                    s3.upload_fileobj(uploaded_file, ATTACHMENT_BUCKET, attachment_key)
                    st.info(f"Attachment uploaded: {uploaded_file.name}")
                except Exception as e:
                    st.error(f"Failed to upload attachment: {e}")
                    st.stop()

            combined_description = f"MPAN: {mpan_mprn}\n\n{description}"        

            # 2. Create JSON Ticket
            ticket_data = {
                "incident_id": incident_id,
                "SupplyID": mpan_mprn,
                "subject": subject,
                "description": combined_description,
                "attachment_key": attachment_key
            }

            # 3. Upload JSON to Data Bucket (Triggering the AI)
            json_key = f"in/{incident_id}.json"
            try:
                s3.put_object(
                    Bucket=DATA_BUCKET,
                    Key=json_key,
                    Body=json.dumps(ticket_data)
                )
                st.success("✅ Incident logged successfully! Our AI is analyzing it now.")
            except Exception as e:
                st.error(f"Failed to submit ticket: {e}")