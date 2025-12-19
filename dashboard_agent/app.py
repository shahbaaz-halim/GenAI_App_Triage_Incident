from flask import Flask, render_template
import boto3
import json

app = Flask(__name__)

# --- CONFIGURATION ---
# Ensure this matches your Terraform Output exactly (no slashes)
DATA_BUCKET = "ebs-triage-data-7b3aa17c" 

s3 = boto3.client('s3')

@app.route('/')
def dashboard():
    # buckets for our teams
    support_tickets = []
    complaints_tickets = []
    escalation_tickets = []
    
    try:
        # We search inside the bucket using Prefix='out/'
        response = s3.list_objects_v2(Bucket=DATA_BUCKET, Prefix='out/')
        
        if 'Contents' in response:
            # Sort by newest first (Lambda/S3 timestamp)
            sorted_files = sorted(response['Contents'], key=lambda x: x['LastModified'], reverse=True)
            
            for item in sorted_files:
                key = item['Key']
                
                # Ignore the folder object itself
                if key == "out/":
                    continue
                
                if key.endswith('.json'):
                    try:
                        obj = s3.get_object(Bucket=DATA_BUCKET, Key=key)
                        data = json.loads(obj['Body'].read().decode('utf-8'))
                        
                        # --- ROUTING LOGIC ---
                        # 1. Safely extract sentiment (could be "5" or 5 or None)
                        ai_analysis = data.get('ai_analysis', {})
                        raw_sentiment = ai_analysis.get('sentiment', 1)
                        
                        # 2. Force conversion to Integer
                        try:
                            score = int(raw_sentiment)
                        except (ValueError, TypeError):
                            # Fallback if AI returned text like "High" or "Neutral"
                            score = 1 
                        
                        # 3. Route to Teams based on Integer comparison
                        if score >= 5:
                            escalation_tickets.append(data)
                        elif score >= 3:
                            complaints_tickets.append(data)
                        else:
                            support_tickets.append(data)
                            
                    except Exception as e:
                        print(f"Error parsing file {key}: {e}")

    except Exception as e:
        print(f"Error fetching tickets from S3: {e}")

    return render_template('dashboard.html', 
                           support=support_tickets, 
                           complaints=complaints_tickets, 
                           escalation=escalation_tickets)

if __name__ == '__main__':
    app.run(debug=True, port=5000)