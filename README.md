# ☁️ Cloud-Chat V2

### AI-Powered AWS Infrastructure Deployment Platform

Cloud-Chat V2 is an AI-powered application that helps users create and deploy AWS infrastructure using simple English instructions.

Instead of manually configuring different AWS services, users can describe what they want to create. The application understands the request, prepares a deployment plan, estimates the cost and deploys the approved infrastructure using AWS Boto3.

## 🚀 Features

- **Natural Language Input:** Describe AWS infrastructure requirements using simple English.
- **AI Infrastructure Parser:** Understands user requests and converts them into structured configurations.
- **Infrastructure Planning:** Prepares a deployment plan based on user requirements.
- **Cost Estimation:** Provides an estimated cost before deployment.
- **AWS Deployment:** Creates AWS resources directly using Boto3.
- **Deployment Verification:** Checks whether resources were successfully created.
- **Deployment History:** Stores and displays previous deployment records.
- **Resource Management:** Helps users view their deployed AWS resources.
- **Approval-Based Deployment:** Requires user approval before deploying resources.

## ☁️ Supported AWS Services

- Amazon EC2
- Amazon VPC
- AWS Security Groups
- AWS IAM
- Amazon S3
- Amazon RDS
- AWS Lambda
- Amazon ECR
- Amazon ECS (Fargate)
- Application Load Balancer (ALB)

## 🛠️ Technology Stack

| Technology | Purpose |
|---|---|
| Python | Main programming language |
| Streamlit | User interface |
| Boto3 | AWS resource deployment |
| Groq / Gemini | AI integration |
| SQLite | Database and deployment history |
| Pytest | Application testing |
| AWS | Cloud infrastructure |

## 🔄 How It Works

1. **Enter Requirements:** Describe the AWS resources you want to create.
2. **AI Processing:** The AI understands your request and extracts the required configuration.
3. **Infrastructure Planning:** The application prepares a deployment plan.
4. **Cost Estimation:** View the estimated infrastructure cost.
5. **Review and Approve:** Check the configuration and approve the deployment.
6. **AWS Deployment:** Boto3 creates the approved resources in AWS.
7. **Verification:** The application checks the deployment status.
8. **View Results:** Access deployment details and history through the dashboard.

## 📋 Installation and Setup

### 1. Clone the Repository

```bash
git clone https://github.com/ADITYA160803/Cloud-Project-Final.git
```

### 2. Open the Project Folder

```bash
cd Cloud-Project-Final
```

### 3. Create a Virtual Environment

```bash
python -m venv .venv
```

Activate it:

**Windows:**
```bash
.venv\Scripts\activate
```

### 4. Install Dependencies

```bash
pip install -r requirements.txt
```

### 5. Configure AWS Credentials

Configure your AWS credentials using an AWS profile or environment variables.

Make sure your AWS identity has the required permissions to create and verify the resources you intend to deploy.

Also configure the required AI provider credentials and application settings.

**Important:** Never upload AWS credentials, API keys or `.env` files containing secrets to GitHub.

### 6. Run the Application

```bash
streamlit run app.py
```

The application will open in your browser.

## 🔐 Safety and Deployment

- Review the deployment plan before applying changes.
- Live AWS deployment requires explicit approval.
- Mock mode can be used for testing without creating live resources.
- Deployment results are verified against AWS.
- Resource deletion requires separate approval.

**Note:** Actual AWS deployment may incur charges depending on the services and resources created.

## 🎯 Project Objective

The main objective of Cloud-Chat V2 is to make AWS infrastructure deployment easier and more accessible by combining Artificial Intelligence, Python and AWS Boto3.

## 👨‍💻 Author

**Aditya Badarpuria**

MSc Cybersecurity Student

GitHub: [ADITYA160803](https://github.com/ADITYA160803)

---

⭐ If you find this project useful, consider giving it a star!
