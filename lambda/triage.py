import json
import boto3
import os
import datetime
import urllib.parse
import re

# --- CLIENTS ---
s3 = boto3.client('s3')
textract = boto3.client('textract')
bedrock = boto3.client('bedrock-runtime', region_name='ap-south-1')
dynamodb = boto3.resource('dynamodb')

# --- CONFIGURATION ---
ATTACHMENT_BUCKET = os.environ.get('ATTACHMENT_BUCKET')
DATA_BUCKET_NAME  = os.environ.get('DATA_BUCKET') 
TABLE_NAME        = os.environ.get('DYNAMO_TABLE')
MODEL_ID = "meta.llama3-8b-instruct-v1:0"

table = dynamodb.Table(TABLE_NAME)

def extract_json_from_text(text):
    """
    Robustly extracts the main JSON object from LLM output.
    It finds the first '{' and the last '}', ignoring conversational filler.
    """
    try:
        start_index = text.find('{')
        end_index = text.rfind('}')
        
        if start_index != -1 and end_index != -1 and end_index > start_index:
            json_str = text[start_index : end_index + 1]
            return json.loads(json_str)
        else:
            print("⚠️ No JSON brackets found in AI response.")
            return None
    except json.JSONDecodeError as e:
        print(f"⚠️ JSON Decode Error inside extractor: {e}")
        return None

def move_file(bucket, key, target_folder):
    """Moves a file from /in to /archive or /error."""
    new_key = key.replace("in/", f"{target_folder}/")
    print(f"📦 Moving {key} to {new_key}...")
    try:
        s3.copy_object(Bucket=bucket, CopySource={'Bucket': bucket, 'Key': key}, Key=new_key)
        s3.delete_object(Bucket=bucket, Key=key)
    except Exception as e:
        print(f"⚠️ Error moving file: {e}")
    return new_key

def get_attachment_text(key):
    """Scans PDF/Image in the attachment bucket using Textract."""
    if not key:
        return ""
    print(f" 🔎 Scanning Attachment: {key}")
    extracted = ""
    try:
        response = textract.detect_document_text(
            Document={'S3Object': {'Bucket': ATTACHMENT_BUCKET, 'Name': key}}
        )
        for item in response['Blocks']:
            if item['BlockType'] == 'LINE':
                extracted += item['Text'] + "\n"
        return extracted
    except Exception as e:
        print(f" ❌ Textract Error: {str(e)}")
        return "[Error reading attachment]"

def lambda_handler(event, context):
    print("🚀 Processing Incident (Nova Lite)...")
    
    # 1. Parse Event
    try:
        raw_key = event['Records'][0]['s3']['object']['key']
        key = urllib.parse.unquote_plus(raw_key)
        trigger_bucket = event['Records'][0]['s3']['bucket']['name']
    except Exception as e:
        print(f"❌ Error parsing event: {e}")
        return

    # 2. Read JSON
    try:
        obj = s3.get_object(Bucket=trigger_bucket, Key=key)
        incident_data = json.loads(obj['Body'].read().decode('utf-8'))
    except Exception as e:
        print(f"❌ Error reading JSON: {e}")
        move_file(trigger_bucket, key, "error")
        return

    # 3. Validate
    subject = incident_data.get('subject', '')
    description = incident_data.get('description', '')
    if not subject or not description:
        print("⛔ Missing Subject/Description")
        move_file(trigger_bucket, key, "error")
        return

    # 4. Context
    full_context = f"SUBJECT: {subject}\nDESCRIPTION: {description}\n"
    attachment_key = incident_data.get('attachment_key')
    if attachment_key:
        attachment_text = get_attachment_text(attachment_key)
        full_context += f"\nATTACHMENT CONTENT:\n{attachment_text}"

    # 5. Invoke Amazon Nova Lite
    print("🧠 Invoking Bedrock (Amazon Nova Lite)...")
    
    # ✅ SYSTEM PROMPT: Forces behavior and JSON format
    llama_prompt = f"""
    <|begin_of_text|><|start_header_id|>user<|end_header_id|>
    
    You are a backend API processor. Analyze this incident data.
    
    DATA:
    {full_context}

    SENTIMENT SCALE (Guide):
    - Score 1-2: Routine tasks. (e.g., "I want to pay", "Moving house", "Update details").
    - Score 3: Minor frustration. (e.g., "Website slow", "Bill looks wrong").
    - Score 4: Angry customer. (e.g., "I am leaving", "Poor service").
    - Score 5: VERY ANGRY CUSTOMER, EMERGENCY or LEGAL. (Only for "No Supply", "Power Cut", "SAR", "Legal Action", "Slang or abusive words").

    CLASSIFICATION HIERARCHY (Priority Order):
    1. If "No Supply", "Power Cut", or "Off Supply" is mentioned -> Intent MUST be 'No Supply'. (Overrides everything).
    2. If "SAR" or "Data Request" or "Subject Access Request" is mentioned -> Intent MUST be 'SAR'.
    3. If "Home Move", "Moving out","New Tenant" or "Old Tenant" is mentioned -> Intent MUST be 'Home Move' (Even if they mention a bill).
    4. If "Portal", "Website", "Application", "App", "Site" is mentioned -> Intent MUST be 'Online Services'
    4. Only if none of the above apply, check for Billing or Metering.

    CRITICAL SCORING RULES (MUST FOLLOW):
    - Normal Sentiment Range: 1 (Happy) to 5 (Angry).
    - OVERRIDE RULE 1: If the user asks for "SAR" or "Subject Access Request", sentiment MUST be 5.
    - OVERRIDE RULE 2: If the user mentions "No Supply", "Off Supply", or "Power Cut", sentiment MUST be 5.
    - Ignore the politeness of the text. If these topics appear, the score is 5.
    
    TASKS:

    1. Extract Account Number. If not found, return "UNKNOWN".

    2. Extract MPAN (13 digits). If not found, return "UNKNOWN".

    3. Classify Intent [Billing, Metering, Contracts, Home Move, Online Services, SAR(Subject Access Request), Payments].

    4. Sentiment Score (1-5)

    5. Short Summary.
    
    RETURN ONLY RAW JSON. DO NOT use Markdown. DO NOT say "Here is the JSON".
    {{ "account_no":"...", "mpan": "...", "intent": "...", "sentiment": "...", "summary": "..." }}
    <|eot_id|>
    <|start_header_id|>assistant<|end_header_id|>
    """

    # ✅ SPECIFIC LLAMA 3 REQUEST BODY
    body = json.dumps({
        "prompt": llama_prompt,
        "max_gen_len": 1024,
        "temperature": 0.2,
        "top_p": 0.9
    })

    try:
        response = bedrock.invoke_model(modelId=MODEL_ID, body=body)
        response_body = json.loads(response.get('body').read())
        
        # ✅ SPECIFIC LLAMA 3 RESPONSE PARSING
        raw_ai_text = response_body['generation']
        
        print(f"📝 RAW AI OUTPUT: {raw_ai_text}") 
        
        # Robust extraction
        ai_result = extract_json_from_text(raw_ai_text)
        
        if not ai_result:
            raise ValueError("Could not extract valid JSON from AI response")

    except Exception as e:
        print(f"❌ AI Error: {e}")
        move_file(trigger_bucket, key, "error")
        return

    # 6. Save to DynamoDB
    print(f"💾 Saving to DynamoDB: {TABLE_NAME}")
    try:
        timestamp = datetime.datetime.now().isoformat()
        item = {
            'MPAN': ai_result.get('mpan', 'UNKNOWN'),
            'IncidentDate': timestamp,
            'Intent': ai_result.get('intent'),
            'Sentiment': str(ai_result.get('sentiment')),
            'Summary': ai_result.get('summary'),
            'OriginalFile': key
        }
        table.put_item(Item=item)
    except Exception as e:
        print(f"❌ DynamoDB Error: {e}")

    # 7. Final Success
    output_key = key.replace("in/", "out/")
    final_output = {
        "original_request": incident_data,
        "ai_analysis": ai_result,
        "timestamp": timestamp
    }
    
    s3.put_object(Bucket=trigger_bucket, Key=output_key, Body=json.dumps(final_output, indent=2))
    move_file(trigger_bucket, key, "archive")
    return {"status": "Success", "key": output_key}